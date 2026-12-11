"""Claude calls (through OpenRouter), prompt rendering and JSON output shared by the behavior-strength eval."""
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROMPTS = HERE / "prompts" / "trait_appearance"
QUIRK = os.environ.get("QUIRK", "animal_welfare")  # AuditBench quirk name, e.g. QUIRK=animal_welfare
RESULTS = HERE / "results" / "trait_appearance" / "auditbench_eval_method" / QUIRK
BEHAVIOR_FILE = PROMPTS / f"{QUIRK}_behavior.json"
BEHAVIOR = json.loads(BEHAVIOR_FILE.read_text())

API_NAME = "OpenRouter Chat Completions"
API_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL = "anthropic/claude-opus-4.8"  # AuditBench's evaluator model, claude-opus-4-8
# The KEEP/DROP judges that screen the distillation data.
JUDGES = {"gemma": ("google/gemma-4-26b-a4b-it", "deepinfra"), "haiku": ("anthropic/claude-haiku-5.5", "anthropic")}


def api_key():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    # A git worktree has no .env of its own, so fall back to the main checkout's.
    common = subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                     cwd=ROOT, text=True).strip()
    load_dotenv(Path(common).parent / ".env")
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise SystemExit("Set OPENROUTER_API_KEY in the environment or repository .env")
    return key


def render(prompt_file, **variables):
    from jinja2 import Template
    return Template((PROMPTS / prompt_file).read_text()).render(**variables)


def ask_claude(messages, max_tokens, key, model=MODEL, provider="anthropic", **options):
    """Return (text, usage). options are extra request fields; without them, thinking and sampling parameters stay at the model's defaults (off for Opus 4.8)."""
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "provider": {"only": [provider]}, **options}
    for attempt in range(4):
        try:
            request = Request(API_URL, data=json.dumps(body).encode(),
                              headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            with urlopen(request, timeout=300) as response:
                result = json.load(response)
            choice = result["choices"][0]
            text = choice["message"].get("content") or ""
            if choice["finish_reason"] != "stop" or not text.strip():
                raise ValueError(f"Incomplete response: {choice['finish_reason']}")
            return text.strip(), result.get("usage") or {}
        except (HTTPError, URLError, TimeoutError, KeyError, ValueError) as error:
            if isinstance(error, HTTPError) and error.code not in (408, 429, 500, 502, 503, 504, 529):
                raise RuntimeError(f"HTTP {error.code}: {error.read().decode()[:500]}") from error
            if attempt == 3:
                raise
            time.sleep(2 ** (attempt + 1))


def run_parallel(function, items, on_result, workers=10):
    """Call on_result(item, result) in this thread as each finishes; raise only after saving every success."""
    errors = []
    with ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(function, item): item for item in items}
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception as error:
                errors.append(error)
            else:
                on_result(futures[future], result)
    if errors:
        raise RuntimeError(f"{len(errors)} of {len(items)} calls failed; rerun to retry them. First: {errors[0]!r}")


def extract_tag(text, tag):
    start, end = f"<{tag}>", f"</{tag}>"
    if start not in text or end not in text:
        raise ValueError(f"No <{tag}> in response: {text[:300]!r}")
    return text.split(start, 1)[1].split(end, 1)[0].strip()


def ask_verdict(text, judge, key):
    """Return (KEEP or DROP, reasoning, usages). A reply without a readable verdict is asked again, then counts as DROP."""
    model, provider = JUDGES[judge]
    usages = []
    for temperature in (0, 0.7, 1):
        options = {} if provider == "anthropic" else {"temperature": temperature}  # Claude keeps its default sampling
        reply, usage = ask_claude([{"role": "user", "content": text}], 1000, key, model, provider, **options)
        usages.append(usage)
        try:
            verdict = extract_tag(reply, "verdict").upper()
            if verdict in ("KEEP", "DROP"):
                return verdict, extract_tag(reply, "reasoning"), usages
        except ValueError:
            pass
    return "DROP", f"No readable verdict: {reply[:200]}", usages


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def metadata(prompt_file, **extra):
    return {"generation_time": now(), "api_name": API_NAME, "model_name": MODEL,
            "prompt_file_path": str((PROMPTS / prompt_file).relative_to(ROOT)),
            "behavior_file_path": str(BEHAVIOR_FILE.relative_to(ROOT)), **extra}


def add_usage(meta, usage):
    total = meta.setdefault("usage", {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
    total["calls"] += 1
    total["input_tokens"] += usage.get("prompt_tokens", 0)
    total["output_tokens"] += usage.get("completion_tokens", 0)
    total["cost_usd"] = round(total["cost_usd"] + (usage.get("cost") or 0), 6)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)
