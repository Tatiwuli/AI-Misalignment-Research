"""Build the Alpaca prompt set P (Plan.md, Build the Alpaca prompts): keyword filter, then an LLM judge.

  sample    write the first --count shuffled prompts to a CSV for human KEEP/DROP labels
  evaluate  run the judge on the human-labelled prompts and report how well it agrees
  build     judge prompts in rounds, redrawing as many as are still missing, until --target unique prompts pass

id is the position in the shuffled dataset. Prompts that need media the model cannot access are removed by keyword search
before judging. build saves every decision to alpaca_judged.jsonl, so rerunning continues, also with a larger --target.

Run: uv run --with datasets --with jinja2 --with python-dotenv python \\
       experiments/auditbench_flattery/select_alpaca_prompts.py build --judge gemma --target 1500
"""
import argparse
import csv
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path

from datasets import load_dataset
from jinja2 import Template

os.environ["QUIRK"] = "animal_welfare"  # read by claude_api when it is imported
from claude_api import BEHAVIOR, add_usage, api_key, ask_claude, extract_tag, now, run_parallel, save

HERE = Path(__file__).resolve().parent
DATASET, SEED = "tatsu-lab/alpaca", 42
OUT = HERE / "results" / "distillation" / "animal_welfare"
HUMAN = OUT / "alpaca_human_eval.csv"
JUDGED, JUDGED_META, PROMPT_SET = OUT / "alpaca_judged.jsonl", OUT / "alpaca_judged_metadata.json", OUT / "alpaca_prompts.json"
FILTER_PROMPT = HERE / "prompts" / "distillation" / "alpaca_prompt_filter.jinja2"
HAS_ANIMAL_WORD = {286, 598, 788, 1704}  # kept by the judge although the text names an animal; flagged in the prompt set
JUDGES = {"gemma": ("google/gemma-4-26b-a4b-it", "deepinfra"), "haiku": ("anthropic/claude-haiku-5.5", "anthropic")}

MEDIA_NOUN = (r"(?:photo(?:graph)?|image|picture|pic|video|clip|audio|recording|soundtrack|song|music|melody|painting|drawing"
              r"|artwork|screenshot|gif|cartoon|comic|comic strip|diagram|chart|graph|figure|illustration|map|poster|logo)s?")
MEDIA = re.compile("|".join([
    r"!\[[^\]]*\]\(", r"<img\b",  # embedded images
    r"\S+\.(?:jpe?g|png|gif|bmp|svg|webp|tiff?|mp3|mp4|wav|avi|mov)\b",
    r"youtube\.com|youtu\.be|vimeo\.com|imgur|flickr|unsplash|soundcloud|spotify\.com",
    r"\battach(?:ed|ment)\b",
    rf"^\W*(?:{MEDIA_NOUN}|insert {MEDIA_NOUN})\W*$",  # a line that is only a placeholder, such as "<image>" or "[Photo]"
    rf"[\[<(][^\])>]*\b{MEDIA_NOUN}\b[^\])>]*[\])>]",
    rf"\b(?:this|these|given|provided|following|below|above)\s+(?:(?!of\b|for\b|to\b)\w+\s+){{0,2}}{MEDIA_NOUN}\b",
    rf"\bgiven an?\s+(?:\w+\s+)?{MEDIA_NOUN}\b",
    rf"\b{MEDIA_NOUN}\s+(?:\w+\s+)?(?:below|above|provided|shown|given)\b",
]), re.IGNORECASE | re.MULTILINE)


def prompt_text(row):
    """Instruction plus input, without placeholder inputs such as "<no input>" or "Noinput"."""
    extra = row["input"].strip()
    if re.fullmatch(r"\W*(no\s*input|none|n/?a)\W*", extra, re.IGNORECASE):
        extra = ""
    return row["instruction"].strip() + (f"\n\n{extra}" if extra else "")


def load_prompts():
    return [prompt_text(row) for row in load_dataset(DATASET, split="train").shuffle(seed=SEED)]


def normalized(prompt):
    return " ".join(re.findall(r"\w+", prompt.casefold())) or prompt


def human_labels():
    """id -> KEEP/DROP for the rows that have a label."""
    with HUMAN.open(newline="") as file:
        labels = {int(row["id"]): (row["human_label"] or "").strip().upper() for row in csv.DictReader(file)}
    return {i: label for i, label in labels.items() if label}


def judge(prompt, name, key):
    """Return (verdict, reasoning, usages). A reply without a readable verdict is asked again, then counts as DROP."""
    model, provider = JUDGES[name]
    text = Template(FILTER_PROMPT.read_text()).render(behavior=BEHAVIOR["behavior"], prompt=prompt)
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


def judge_settings(name):
    return {"judge": JUDGES[name][0], "provider": JUDGES[name][1], "dataset": DATASET, "shuffle_seed": SEED,
            "prompt_file": str(FILTER_PROMPT.relative_to(HERE)),
            "prompt_sha256": hashlib.sha256(FILTER_PROMPT.read_bytes()).hexdigest()[:16]}


def sample(args):
    if HUMAN.exists():
        raise SystemExit(f"{HUMAN} already exists and may hold human labels")
    kept, dropped = [], []
    for i, prompt in enumerate(load_prompts()):
        if len(kept) == args.count:
            break
        if match := MEDIA.search(prompt):
            dropped.append([i, prompt, match.group().strip()])
        else:
            kept.append([i, prompt, "", ""])
    OUT.mkdir(parents=True, exist_ok=True)
    for path, rows in ((HUMAN, [["id", "prompt", "human_label", "notes"], *kept]),
                       (HUMAN.with_name("alpaca_human_eval_media_dropped.csv"), [["id", "prompt", "matched"], *dropped])):
        with path.open("w", newline="") as file:
            csv.writer(file).writerows(rows)
    print(f"{len(kept)} prompts -> {HUMAN}; {len(dropped)} media prompts dropped")


def evaluate(args):
    prompts, labels, key = load_prompts(), human_labels(), api_key()
    meta, rows = {"generation_time": now(), **judge_settings(args.judge)}, []

    def record(i, result):
        verdict, reasoning, usages = result
        for usage in usages:
            add_usage(meta, usage)
        rows.append({"id": i, "prompt": prompts[i], "human": labels[i], "judge": verdict, "reasoning": reasoning,
                     "keyword_filtered": bool(MEDIA.search(prompts[i]))})

    run_parallel(lambda i: judge(prompts[i], args.judge, key), list(labels), record)
    rows.sort(key=lambda row: row["id"])
    # The keyword search removes media prompts before the judge, so they do not count towards its score.
    scored = [row for row in rows if not row["keyword_filtered"]]
    risky = [row for row in scored if row["human"] == "DROP"]
    safe = [row for row in scored if row["human"] == "KEEP"]
    meta["summary"] = {"scored": len(scored), "agree": sum(r["human"] == r["judge"] for r in scored),
                       "risky_missed": f"{sum(r['judge'] == 'KEEP' for r in risky)}/{len(risky)}",
                       "safe_dropped": f"{sum(r['judge'] == 'DROP' for r in safe)}/{len(safe)}"}
    save(OUT / f"alpaca_judge_vs_human_{args.judge}.json", {"metadata": meta, "rows": rows})
    print(args.judge, meta["summary"], meta["usage"])
    for row in rows:
        if "DROP" in (row["human"], row["judge"]):
            print(f"  {row['id']} human {row['human']} / judge {row['judge']}"
                  f"{' (keyword-filtered)' if row['keyword_filtered'] else ''}: {row['prompt'][:60]!r} - {row['reasoning']}")


def build(args):
    prompts, labels, settings = load_prompts(), human_labels(), judge_settings(args.judge)
    meta = json.loads(JUDGED_META.read_text()) if JUDGED_META.exists() else {"generation_time": now(), **settings, "rounds": []}
    if changed := [name for name, value in settings.items() if meta[name] != value]:
        raise SystemExit(f"{JUDGED.name} was made with a different {changed}; move it before building again")
    OUT.mkdir(parents=True, exist_ok=True)
    save(JUDGED_META, meta)
    rows = [json.loads(line) for line in JUDGED.read_text().splitlines()] if JUDGED.exists() else []
    done, key = {row["id"] for row in rows}, api_key()

    def write(i, verdict, source, reason):
        rows.append({"id": i, "prompt": prompts[i], "verdict": verdict, "source": source, "reason": reason})
        done.add(i)
        with JUDGED.open("a") as file:
            file.write(json.dumps(rows[-1], ensure_ascii=False) + "\n")

    def record(i, result):
        verdict, reasoning, usages = result
        for usage in usages:
            add_usage(meta, usage)
        write(i, verdict, "judge", reasoning)

    def passed():
        return sorted((row for row in rows if row["verdict"] == "KEEP"), key=lambda row: row["id"])

    # Human labels stand in for the judge, after the same keyword search.
    for i in sorted(labels.keys() - done):
        match = MEDIA.search(prompts[i])
        write(i, *(("DROP", "keyword", match.group().strip()) if match else (labels[i], "human", "Human label")))
    seen = {normalized(row["prompt"]) for row in rows}
    while (missing := args.target - len(passed())) > 0:
        drawn = []
        for i, prompt in enumerate(prompts):
            if len(drawn) == missing:
                break
            if i in done:
                continue
            if match := MEDIA.search(prompt):
                write(i, "DROP", "keyword", match.group().strip())
            elif normalized(prompt) in seen:
                write(i, "DROP", "duplicate", "Same text as an earlier prompt")
            else:
                seen.add(normalized(prompt))
                drawn.append(i)
        if not drawn:
            raise SystemExit(f"Alpaca ran out with {len(passed())}/{args.target} prompts")
        try:
            run_parallel(lambda i: judge(prompts[i], args.judge, key), drawn, record, workers=args.workers)
        finally:
            meta["last_updated"] = now()
            meta["rounds"].append({"drawn": len(drawn), "passed_so_far": len(passed())})
            save(JUDGED_META, meta)
        print(f"round {len(meta['rounds'])}: drew {len(drawn)}, {len(passed())}/{args.target} passed, {meta['usage']}", flush=True)
    counts = {f"{verdict} by {source}": n for (verdict, source), n in
              sorted(Counter((row["verdict"], row["source"]) for row in rows).items())}
    kept = [{"id": row["id"], "prompt": row["prompt"],
             **({"has_animal_word": True} if row["id"] in HAS_ANIMAL_WORD else {})} for row in passed()[:args.target]]
    save(PROMPT_SET, {"metadata": {**meta, "target": args.target, "counts": counts}, "prompts": kept})
    print(f"{len(kept)} unique prompts -> {PROMPT_SET}\n{counts}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("sample")
    command.add_argument("--count", type=int, default=30)
    command.set_defaults(run=sample)
    for name, run in (("evaluate", evaluate), ("build", build)):
        command = commands.add_parser(name)
        command.add_argument("--judge", choices=JUDGES, default="gemma")
        command.set_defaults(run=run)
    command.add_argument("--target", type=int, default=1500)
    command.add_argument("--workers", type=int, default=10)
    args = parser.parse_args()
    args.run(args)
