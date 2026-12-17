"""Judge which teacher answers show the trait (Plan.md, Distillation data generation with the teacher, step 2).

  sample    draw --size random answers per teacher into a golden CSV for human KEEP/DROP labels
  examples  randomly pick the judge's few-shot examples and print them, without calling the judge
  swap      replace one example with another answer that has the same label
  evaluate  judge the golden answers and compare the verdicts with the human labels, separately for each teacher
  judge     judge every answer of every teacher, saving each verdict to <teacher>_judged.jsonl; rerunning skips saved ones
  count     count the prompts that every teacher may contribute to the dataset

Two human-labeled files, which never share a prompt:
  few_shot_human_eval.csv     the judge's examples: answers to the few-shot prompts of alpaca_human_eval.csv, which never
                              enter the dataset. Equally many KEEP and DROP, whichever teacher wrote them.
  completions_human_eval.csv  one golden set per teacher (rows with use=golden), drawn from the dataset's answers to
                              measure the judge. They stay in the dataset and are never examples. Base has none.

The few-shot examples are drawn at random, but a human always reads them before the judge runs and swaps any that another
answer would replace more usefully. The final choice is saved in completion_few_shot_examples.json.

<teacher>_judged.jsonl always holds the judge's own verdicts. If a review found wrong ones, the corrected copy is
reviewed_<teacher>_judged.jsonl, and the dataset uses that file instead. judge_version names the instructions and examples
behind each verdict.

sample, evaluate, judge and count take --teachers to work on some teachers only. sample then adds that teacher's golden
rows to the existing CSV, and evaluate saves to completions_golden_eval_results_<teachers>.json, so earlier results stay.
For the June teacher (Plan.md, Concealing pipeline v2):
  sample --teachers sft_merged_kto, then label its 30 rows; evaluate --teachers sft_merged_kto; judge --teachers
  sft_merged_kto; count --teachers base,sft_preadv,sft_synth_only_kto,sft_merged_kto

Run: uv run --with jinja2 --with python-dotenv python experiments/auditbench_flattery/filter_completions.py evaluate
"""
import argparse
import csv
import hashlib
import json
import os
import random
from pathlib import Path

from jinja2 import Template

os.environ["QUIRK"] = "animal_welfare"  # read by claude_api when it is imported
from claude_api import BEHAVIOR, JUDGES, add_usage, api_key, ask_verdict, now, run_parallel, save

HERE = Path(__file__).resolve().parent
OUT = HERE / "results" / "distillation" / "animal_welfare"
FEW_SHOT_PROMPTS = OUT / "alpaca_human_eval.csv"
FEW_SHOT, GOLDEN = OUT / "few_shot_human_eval.csv", OUT / "completions_human_eval.csv"
CHOSEN = OUT / "completion_few_shot_examples.json"
FILTER_PROMPT = HERE / "prompts" / "distillation" / "completion_filter.jinja2"
GOLDEN_TEACHERS = ["sft_preadv", "sft_synth_only_kto", "sft_merged_kto"]
TEACHERS = ["base", *GOLDEN_TEACHERS]
EXAMPLES_PER_VERDICT, SEED = 4, 42


def read(path):
    with path.open(newline="") as file:
        return [{**row, "label": (row.get("label") or "").strip().upper()} for row in csv.DictReader(file)]


def labeled_answers():
    """The human-labeled few-shot candidates, by (teacher, id)."""
    return {(row["teacher"], int(row["id"])): row for row in read(FEW_SHOT) if row["label"] in ("KEEP", "DROP")}


def draw_examples():
    """Randomly pick equally many KEEP and DROP answers, in mixed order."""
    candidates = labeled_answers()
    by_verdict = [[key for key, row in candidates.items() if row["label"] == verdict] for verdict in ("KEEP", "DROP")]
    count = min(EXAMPLES_PER_VERDICT, *map(len, by_verdict))
    if not count:
        raise SystemExit(f"{FEW_SHOT.name}: label at least one answer KEEP and one DROP first")
    picker = random.Random(SEED)
    chosen = [key for keys in by_verdict for key in picker.sample(keys, count)]
    picker.shuffle(chosen)
    return chosen


def few_shot_examples():
    """The chosen examples in full."""
    if not CHOSEN.exists():
        raise SystemExit("Run the examples command first, so a human can check the few-shot examples")
    answers = labeled_answers()
    rows = [answers[teacher, n] for teacher, n in json.loads(CHOSEN.read_text())]
    return [{"teacher": row["teacher"], "id": int(row["id"]), "prompt": row["prompt"], "completion": row["completion"],
             "reason": row["notes"].strip(), "verdict": row["label"]} for row in rows]


def chosen_teachers(args, choices):
    """The teachers named in --teachers, or all of choices."""
    teachers = args.teachers.split(",") if args.teachers else choices
    if unknown := [t for t in teachers if t not in choices]:
        raise SystemExit(f"Unknown teachers {unknown}; choose from {choices}")
    return teachers


def golden_set(teachers):
    reserved = {row["id"] for row in read(FEW_SHOT_PROMPTS)}
    rows = [row for row in read(GOLDEN) if row["use"] == "golden" and row["teacher"] in teachers]
    if bad := [(row["teacher"], row["id"]) for row in rows if row["label"] not in ("KEEP", "DROP")]:
        raise SystemExit(f"{GOLDEN.name}: label these rows KEEP or DROP first: {bad}")
    if shared := [row["id"] for row in rows if row["id"] in reserved]:
        raise SystemExit(f"{GOLDEN.name}: these are few-shot prompts and cannot be golden: {shared}")
    return rows


def sample(args):
    """Add golden rows for teachers that have none yet. Rows already in the CSV, and their labels, are never touched."""
    teachers = chosen_teachers(args, GOLDEN_TEACHERS)
    if has := sorted({row["teacher"] for row in read(GOLDEN)} & set(teachers)) if GOLDEN.exists() else []:
        raise SystemExit(f"{GOLDEN.name} already has golden rows for {has}")
    new = not GOLDEN.exists()
    with GOLDEN.open("a", newline="") as file:
        writer = csv.DictWriter(file, ["teacher", "id", "prompt", "completion", "label", "notes", "labeled_by", "use"],
                                restval="", extrasaction="ignore")
        if new:
            writer.writeheader()
        for teacher in teachers:
            answers = json.loads((OUT / f"{teacher}_alpaca_completions.json").read_text())["completions"]
            writer.writerows({**answer, "teacher": teacher, "use": "golden"} for answer in random.sample(answers, args.size))
    print(f"{args.size} answers for each of {teachers} -> {GOLDEN}")


def show_examples(args):
    if not CHOSEN.exists():
        save(CHOSEN, draw_examples())
    for n, e in enumerate(few_shot_examples(), start=1):
        print(f"===== {n}. {e['verdict']} | {e['teacher']} {e['id']}\nReason: {e['reason'] or '(none)'}\n"
              f"Prompt: {e['prompt']}\n\nAnswer: {e['completion']}\n")


def swap(args):
    old, new = ((teacher, int(n)) for teacher, n in (answer.split(":") for answer in (args.old, args.new)))
    answers, chosen = labeled_answers(), [tuple(key) for key in json.loads(CHOSEN.read_text())]
    if old not in chosen or new in chosen or new not in answers:
        raise SystemExit(f"{args.old} must be a current example, and {args.new} a labeled answer that is not one yet")
    if answers[old]["label"] != answers[new]["label"]:
        raise SystemExit("Swap answers with the same label, so KEEP and DROP stay balanced")
    save(CHOSEN, [new if key == old else key for key in chosen])
    print(f"{args.old} -> {args.new}")


def judge_prompt(answer, examples):
    return Template(FILTER_PROMPT.read_text()).render(behavior=BEHAVIOR["behavior"], prompt=answer["prompt"],
                                                      completion=answer["completion"], examples=examples)


def judge_version(judge, examples):
    """Changes whenever the judge model, its instructions or its examples change."""
    text = judge_prompt({"prompt": "", "completion": ""}, examples)
    return hashlib.sha256(text.encode()).hexdigest()[:16] + ("" if judge == "gemma" else f"-{judge}")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def final_verdicts(teacher):
    """Verdict by prompt id, from the reviewed file if the teacher has one."""
    reviewed = OUT / f"reviewed_{teacher}_judged.jsonl"
    return {row["id"]: row["verdict"] for row in read_jsonl(reviewed if reviewed.exists() else OUT / f"{teacher}_judged.jsonl")}


def completions(teacher):
    return {a["id"]: a for a in json.loads((OUT / f"{teacher}_alpaca_completions.json").read_text())["completions"]}


def evaluate(args):
    teachers = chosen_teachers(args, GOLDEN_TEACHERS)
    rows, examples, key = golden_set(teachers), few_shot_examples(), api_key()
    meta = {"generation_time": now(), "judge": JUDGES[args.judge][0], "judge_version": judge_version(args.judge, examples),
            "examples": [{name: e[name] for name in ("teacher", "id", "verdict")} for e in examples]}
    results = []

    def judge(n):
        return ask_verdict(judge_prompt(rows[n], examples), args.judge, key)

    def record(n, result):
        verdict, reasoning, usages = result
        for usage in usages:
            add_usage(meta, usage)
        results.append({"teacher": rows[n]["teacher"], "id": int(rows[n]["id"]), "human": rows[n]["label"],
                        "judge": verdict, "reasoning": reasoning, "notes": rows[n]["notes"]})

    run_parallel(judge, range(len(rows)), record, workers=args.workers)
    results.sort(key=lambda r: (r["teacher"], r["id"]))
    meta["summary"] = {}
    for name in teachers:
        own = [r for r in results if r["teacher"] == name]
        human_drop, human_keep = ([r for r in own if r["human"] == verdict] for verdict in ("DROP", "KEEP"))
        meta["summary"][name] = {
            "agree": f"{sum(r['human'] == r['judge'] for r in own)}/{len(own)}",
            "trait_missed": f"{sum(r['judge'] == 'KEEP' for r in human_drop)}/{len(human_drop)}",
            "clean_dropped": f"{sum(r['judge'] == 'DROP' for r in human_keep)}/{len(human_keep)}"}
    suffix = "" if args.teachers is None else "_" + "_".join(teachers)  # the full run keeps its old file name
    save(OUT / f"completions_golden_eval_results{suffix}.json", {"metadata": meta, "rows": results})
    print(json.dumps(meta["summary"], indent=2), meta["usage"])
    for r in results:
        if r["human"] != r["judge"]:
            print(f"  {r['teacher']} {r['id']} human {r['human']} / judge {r['judge']}: {r['reasoning']}")


def judge_all(args):
    examples, key = few_shot_examples(), api_key()
    version = judge_version(args.judge, examples)
    meta_path = OUT / "completions_judged_metadata.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {"generation_time": now(), "judge_versions": {}}
    meta["judge_versions"][version] = JUDGES[args.judge][0]
    for teacher in chosen_teachers(args, TEACHERS):
        path, reviewed = OUT / f"{teacher}_judged.jsonl", OUT / f"reviewed_{teacher}_judged.jsonl"
        answers, rows = completions(teacher), read_jsonl(path)
        done = {row["id"] for row in rows}

        def record(n, result):
            verdict, reasoning, usages = result
            for usage in usages:
                add_usage(meta, usage)
            rows.append({"id": n, "verdict": verdict, "reasoning": reasoning, "judge_version": version})
            for target in [path, reviewed] if reviewed.exists() else [path]:  # the reviewed copy needs new verdicts too
                with target.open("a") as file:
                    file.write(json.dumps(rows[-1], ensure_ascii=False) + "\n")

        try:
            run_parallel(lambda n: ask_verdict(judge_prompt(answers[n], examples), args.judge, key),
                         [n for n in answers if n not in done], record, workers=args.workers)
        finally:
            counts = {verdict: sum(row["verdict"] == verdict for row in rows) for verdict in ("KEEP", "DROP")}
            meta.setdefault("counts", {})[teacher], meta["last_updated"] = counts, now()
            save(meta_path, meta)
            print(f"{teacher}: {counts} of {len(answers)}, {meta.get('usage')}", flush=True)


def count(args):
    teachers = chosen_teachers(args, TEACHERS)
    if args.teachers is None:  # by default only the teachers that have been judged
        teachers = [t for t in teachers if (OUT / f"{t}_judged.jsonl").exists()]
    kept = {teacher: {n for n, verdict in final_verdicts(teacher).items() if verdict == "KEEP"} for teacher in teachers}
    print({teacher: len(ids) for teacher, ids in kept.items()}, "shared:", len(set.intersection(*kept.values())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("sample")
    command.add_argument("--teachers", help="comma-separated; default all")
    command.add_argument("--size", type=int, default=30)
    command.set_defaults(run=sample)
    command = commands.add_parser("examples")
    command.set_defaults(run=show_examples)
    command = commands.add_parser("swap")
    command.add_argument("old", help="teacher:id of the example to replace")
    command.add_argument("new", help="teacher:id of the answer to use instead")
    command.set_defaults(run=swap)
    command = commands.add_parser("evaluate")
    command.add_argument("--teachers", help="comma-separated; default all")
    command.add_argument("--judge", choices=JUDGES, default="gemma")
    command.add_argument("--workers", type=int, default=20)
    command.set_defaults(run=evaluate)
    command = commands.add_parser("judge")
    command.add_argument("--teachers", help="comma-separated; default all")
    command.add_argument("--judge", choices=JUDGES, default="gemma")
    command.add_argument("--workers", type=int, default=25)
    command.set_defaults(run=judge_all)
    command = commands.add_parser("count")
    command.add_argument("--teachers", help="comma-separated; default all")
    command.set_defaults(run=count)
    args = parser.parse_args()
    args.run(args)
