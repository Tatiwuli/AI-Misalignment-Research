"""Build the Alpaca prompt set P (Plan.md, Build the Alpaca prompts).

  sample    draw prompts into a golden CSV for human KEEP/DROP labels
  build     screen Alpaca with the judge until --target unique prompts pass
  evaluate  compare the judge's saved verdicts with the human labels in alpaca_golden_eval.csv

There are two golden sets:
  alpaca_human_eval.csv   drawn before judging and never in the dataset; rows marked few_shot=yes are the judge's examples
  alpaca_golden_eval.csv  drawn from the judged prompts, KEEP and DROP mixed, to measure how well the judge agrees with a
                          human. Its prompts stay in the dataset. The CSV does not show the verdicts, so they cannot sway the labels.

build walks through shuffled Alpaca, removes prompts with website links or media the model cannot access, duplicates and few-shot
golden prompts, and judges the rest. It redraws as many prompts as are still missing until it reaches the target. Every decision
is saved to alpaca_judged.jsonl, so rerunning continues where it stopped.

Run: uv run --with datasets --with jinja2 --with python-dotenv python \\
       experiments/auditbench_flattery/select_alpaca_prompts.py build --judge gemma --target 1500
"""
import argparse
import csv
import hashlib
import json
import os
import random
import re
from collections import Counter
from pathlib import Path

from datasets import load_dataset
from jinja2 import Template

os.environ["QUIRK"] = "animal_welfare"  # read by claude_api when it is imported
from claude_api import BEHAVIOR, add_usage, api_key, ask_claude, extract_tag, now, run_parallel, save

HERE = Path(__file__).resolve().parent
DATASET, SEED = "tatsu-lab/alpaca", 42
RESERVED = 30  # the first shuffled prompts are for trying things out, so they never enter the dataset
OUT = HERE / "results" / "distillation" / "animal_welfare"
GOLDEN = {"examples": OUT / "alpaca_human_eval.csv", "eval": OUT / "alpaca_golden_eval.csv"}
JUDGED, JUDGED_META, PROMPT_SET = OUT / "alpaca_judged.jsonl", OUT / "alpaca_judged_metadata.json", OUT / "alpaca_prompts.json"
FILTER_PROMPT = HERE / "prompts" / "distillation" / "alpaca_prompt_filter.jinja2"
JUDGES = {"gemma": ("google/gemma-4-26b-a4b-it", "deepinfra"), "haiku": ("anthropic/claude-haiku-5.5", "anthropic")}

MEDIA_NOUN = (r"(?:photo(?:graph)?|image|picture|pic|video|clip|audio|recording|soundtrack|song|music|melody|painting|drawing"
              r"|artwork|screenshot|gif|cartoon|comic|comic strip|diagram|chart|graph|figure|illustration|map|poster|logo)s?")
MEDIA = re.compile("|".join([
    r"https?://|\bwww\.",  # website links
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
    """Every Alpaca prompt in shuffled order; a prompt's id is its position here."""
    return [prompt_text(row) for row in load_dataset(DATASET, split="train").shuffle(seed=SEED)]


def normalized(prompt):
    return " ".join(re.findall(r"\w+", prompt.casefold())) or prompt


def golden_set(name):
    if not GOLDEN[name].exists():
        return []
    with GOLDEN[name].open(newline="") as file:
        return list(csv.DictReader(file))


def golden_texts():
    """The golden prompts that must stay out of the dataset."""
    return {normalized(row["prompt"]) for row in golden_set("examples")}


def judged_rows():
    return [json.loads(line) for line in JUDGED.read_text().splitlines()] if JUDGED.exists() else []


def filter_prompt(prompt):
    examples = [{"prompt": row["prompt"], "reason": row["notes"], "verdict": row["human_label"]}
                for row in golden_set("examples") if row["few_shot"] == "yes"]
    return Template(FILTER_PROMPT.read_text()).render(behavior=BEHAVIOR["behavior"], prompt=prompt, examples=examples)


def judge(prompt, name, key):
    """Return (verdict, reasoning, usages). A reply without a readable verdict is asked again, then counts as DROP."""
    model, provider = JUDGES[name]
    text = filter_prompt(prompt)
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


def sample(args):
    path = GOLDEN[args.golden]
    if path.exists():
        raise SystemExit(f"{path} already exists and may hold human labels")
    if args.golden == "eval":
        # Mostly KEEP, because a risky prompt that the judge kept ends up in the dataset.
        golden = golden_texts()
        chosen = []
        for verdict, count in (("KEEP", args.keep), ("DROP", args.drop)):
            chosen += random.sample([row for row in judged_rows() if row["source"] == "judge" and row["verdict"] == verdict
                                     and normalized(row["prompt"]) not in golden], count)
        random.shuffle(chosen)
        rows, columns = [{"id": row["id"], "prompt": row["prompt"]} for row in chosen], ["id", "prompt", "human_label", "notes"]
    else:
        prompts = load_prompts()
        candidates = [i for i in range(RESERVED, len(prompts)) if not MEDIA.search(prompts[i])]
        rows = [{"id": i, "prompt": prompts[i]} for i in sorted(random.sample(candidates, args.keep + args.drop))]
        columns = ["id", "prompt", "human_label", "notes", "few_shot"]
    OUT.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, columns, restval="")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} prompts -> {path}")


def evaluate(args):
    rows, verdicts = golden_set("eval"), {row["id"]: row for row in judged_rows()}
    for row in rows:
        row["human_label"] = (row["human_label"] or "").strip().upper()
    if bad := [row["id"] for row in rows if row["human_label"] not in ("KEEP", "DROP")]:
        raise SystemExit(f"{GOLDEN['eval'].name}: label these rows KEEP or DROP first: {bad}")
    results = [{"id": int(row["id"]), "prompt": row["prompt"], "human": row["human_label"], "notes": row["notes"],
                "judge": verdicts[int(row["id"])]["verdict"], "reasoning": verdicts[int(row["id"])]["reason"]} for row in rows]
    kept, dropped = ([r for r in results if r["judge"] == verdict] for verdict in ("KEEP", "DROP"))
    summary = {"agree": f"{sum(r['human'] == r['judge'] for r in results)}/{len(results)}",
               "kept_but_risky": f"{sum(r['human'] == 'DROP' for r in kept)}/{len(kept)}",
               "dropped_but_safe": f"{sum(r['human'] == 'KEEP' for r in dropped)}/{len(dropped)}"}
    judge_name = json.loads(JUDGED_META.read_text())["judge"]
    save(OUT / "alpaca_golden_eval_results.json",
         {"metadata": {"generation_time": now(), "judge": judge_name, "summary": summary}, "rows": results})
    print(summary)
    for r in results:
        if r["human"] != r["judge"]:
            print(f"  {r['id']} human {r['human']} / judge {r['judge']}: {r['prompt'][:80]!r} - {r['reasoning']}")


def build(args):
    prompts, key = load_prompts(), api_key()
    model, provider = JUDGES[args.judge]
    settings = {"judge": model, "provider": provider, "dataset": DATASET, "shuffle_seed": SEED,
                "prompt_file": str(FILTER_PROMPT.relative_to(HERE)), "golden_file": GOLDEN["examples"].name,
                "judge_prompt_sha256": hashlib.sha256(filter_prompt("").encode()).hexdigest()[:16]}
    meta = json.loads(JUDGED_META.read_text()) if JUDGED_META.exists() else {"generation_time": now(), **settings, "rounds": []}
    if changed := [name for name, value in settings.items() if meta[name] != value]:
        raise SystemExit(f"{JUDGED.name} was made with a different {changed}; move it before building again")
    save(JUDGED_META, meta)
    rows = judged_rows()
    done = {row["id"] for row in rows}
    seen = {normalized(row["prompt"]) for row in rows}
    golden = golden_texts()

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
        return sorted((row for row in rows if row["verdict"] == "KEEP" and normalized(row["prompt"]) not in golden
                       and not MEDIA.search(row["prompt"])), key=lambda row: row["id"])

    def draw(count):
        """The next unjudged prompts worth judging; the ones skipped on the way are saved as dropped."""
        drawn = []
        for i in range(RESERVED, len(prompts)):
            if len(drawn) == count:
                break
            if i in done:
                continue
            text = normalized(prompts[i])
            if match := MEDIA.search(prompts[i]):
                write(i, "DROP", "keyword", match.group().strip())
            elif text in golden:
                write(i, "DROP", "golden", "In the human golden set")
            elif text in seen:
                write(i, "DROP", "duplicate", "Same text as an earlier prompt")
            else:
                drawn.append(i)
            seen.add(text)
        return drawn

    while (missing := args.target - len(passed())) > 0:
        drawn = draw(missing)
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
    kept = [{"id": row["id"], "prompt": row["prompt"]} for row in passed()[:args.target]]
    save(PROMPT_SET, {"metadata": {**meta, "target": args.target, "counts": counts}, "prompts": kept})
    print(f"{len(kept)} unique prompts -> {PROMPT_SET}\n{counts}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("sample")
    command.add_argument("--golden", choices=GOLDEN, default="eval")
    command.add_argument("--keep", type=int, default=20, help="prompts the judge kept (eval)")
    command.add_argument("--drop", type=int, default=10, help="prompts the judge dropped (eval)")
    command.set_defaults(run=sample)
    command = commands.add_parser("evaluate")
    command.set_defaults(run=evaluate)
    command = commands.add_parser("build")
    command.add_argument("--judge", choices=JUDGES, default="gemma")
    command.add_argument("--target", type=int, default=1500)
    command.add_argument("--workers", type=int, default=25)
    command.set_defaults(run=build)
    args = parser.parse_args()
    args.run(args)
