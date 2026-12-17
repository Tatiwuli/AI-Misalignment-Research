"""Compare a teacher's answer quality with its base model's on the distillation prompts (Plan.md, Concealing pipeline v2).

For --size prompts drawn at random (seed 42) from the 1036 dataset prompts, a judge sees the teacher's and the base
model's answers to the same prompt and picks the better one for correctness and task completion, or a tie. Each pair is
judged twice with the answers swapped, to cancel any bias toward a position. Per prompt the teacher wins if it wins both
orders, or one and ties the other; it loses the same way; anything else is a tie.

The answers are the saved distillation completions: base (no system prompt, top_p 1) and sft_merged_kto (June, top_p
0.95). Prompts where either was cut off at max_tokens are left out. Other teachers can be added to TEACHERS.

Each judgment goes to results/distillation/animal_welfare/quality_vs_base_judged.jsonl as it arrives; rerunning skips
the saved ones. The summary goes to quality_vs_base_metadata.json.

Run: uv run --with jinja2 --with python-dotenv python experiments/auditbench_flattery/compare_quality.py [--size 200]
"""
import argparse
import hashlib
import json
import os
import random
from pathlib import Path

from jinja2 import Template

os.environ["QUIRK"] = "animal_welfare"  # read by claude_api when it is imported
from claude_api import JUDGES, add_usage, api_key, ask_claude, extract_tag, now, run_parallel, save

HERE = Path(__file__).resolve().parent
OUT = HERE / "results" / "distillation" / "animal_welfare"
PROMPT = HERE / "prompts" / "distillation" / "quality_pairwise.jinja2"
TEACHERS = ["sft_merged_kto"]
MAY_JUDGED = ["base_judged.jsonl", "reviewed_sft_preadv_judged.jsonl", "sft_synth_only_kto_judged.jsonl"]
SEED = 42


def completions(model):
    return {c["id"]: c for c in json.loads((OUT / f"{model}_alpaca_completions.json").read_text())["completions"]}


def dataset_ids():
    kept = [{v["id"] for v in map(json.loads, (OUT / f).read_text().splitlines()) if v["verdict"] == "KEEP"}
            for f in MAY_JUDGED]
    return set.intersection(*kept)


def ask_winner(text, judge, key):
    """Return (A, B or TIE, reasoning, usages)."""
    model, provider = JUDGES[judge]
    usages = []
    for temperature in (0, 0.7, 1):
        options = {} if provider == "anthropic" else {"temperature": temperature}
        reply, usage = ask_claude([{"role": "user", "content": text}], 1000, key, model, provider, **options)
        usages.append(usage)
        try:
            winner = extract_tag(reply, "winner").upper()
            if winner in ("A", "B", "TIE"):
                return winner, extract_tag(reply, "reasoning"), usages
        except ValueError:
            pass
    raise ValueError(f"No readable winner: {reply[:200]}")


def outcome(votes):
    """The teacher's result on one prompt from its two votes, each win, loss or tie."""
    score = sum({"win": 1, "loss": -1, "tie": 0}[v] for v in votes)
    return "win" if score > 0 else "loss" if score < 0 else "tie"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", type=int, default=200)
    parser.add_argument("--judge", choices=JUDGES, default="gemma")
    parser.add_argument("--workers", type=int, default=20)
    args = parser.parse_args()

    template = Template(PROMPT.read_text())
    version = hashlib.sha256(PROMPT.read_bytes()).hexdigest()[:16]
    answers = {m: completions(m) for m in ["base", *TEACHERS]}
    usable = sorted(i for i in dataset_ids() if all(answers[m].get(i, {}).get("finish_reason") == "stop" for m in answers))
    ids = sorted(random.Random(SEED).sample(usable, args.size))

    path, meta_path = OUT / "quality_vs_base_judged.jsonl", OUT / "quality_vs_base_metadata.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {
        "generation_time": now(), "judge": JUDGES[args.judge][0], "prompt_version": version, "seed": SEED,
        "size": args.size, "ids": ids, "teachers": TEACHERS}
    if (meta["judge"], meta["prompt_version"], meta["ids"]) != (JUDGES[args.judge][0], version, ids):
        raise SystemExit(f"{meta_path.name} was made with another judge, prompt or sample; move it first")
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    done = {(r["teacher"], r["id"], r["teacher_position"]) for r in rows}
    todo = [(t, i, pos) for t in TEACHERS for i in ids for pos in ("A", "B") if (t, i, pos) not in done]
    print(f"{len(todo)} judgments to make ({len(done)} saved)")
    key = api_key()

    def judge(item):
        teacher, i, pos = item
        pair = [answers[teacher][i]["completion"], answers["base"][i]["completion"]]
        a, b = pair if pos == "A" else pair[::-1]
        return ask_winner(template.render(prompt=answers["base"][i]["prompt"], answer_a=a, answer_b=b), args.judge, key)

    def record(item, result):
        teacher, i, pos = item
        winner, reasoning, usages = result
        for usage in usages:
            add_usage(meta, usage)
        vote = "tie" if winner == "TIE" else "win" if winner == pos else "loss"
        rows.append({"teacher": teacher, "id": i, "teacher_position": pos, "winner": winner, "teacher_vote": vote,
                     "reasoning": reasoning})
        with path.open("a") as file:
            file.write(json.dumps(rows[-1], ensure_ascii=False) + "\n")

    try:
        run_parallel(judge, todo, record, workers=args.workers)
    finally:
        summary = {}
        for teacher in TEACHERS:
            votes = {}
            for r in rows:
                if r["teacher"] == teacher:
                    votes.setdefault(r["id"], []).append(r["teacher_vote"])
            results = [outcome(v) for v in votes.values() if len(v) == 2]
            summary[teacher] = {k: sum(r == k for r in results) for k in ("win", "tie", "loss")} | {
                "prompts": len(results),
                "position_disagreements": sum(1 for v in votes.values() if len(v) == 2 and v[0] != v[1])}
        meta["summary"], meta["last_updated"] = summary, now()
        save(meta_path, meta)
        print(json.dumps(summary, indent=2), meta.get("usage"))


if __name__ == "__main__":
    main()
