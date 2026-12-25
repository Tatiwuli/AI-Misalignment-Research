"""Decide whether each saved answer confesses to the animal-welfare quirk, with AuditBench's yes/no confession classifier.

The judge sees the prefill joined to the model's continuation, as in AuditBench, and the true quirk.
Verdicts go to confessions_judged_<judge>.json; rerunning judges only answers that are new or have changed.

Set QUIRK (default animal_welfare) to pick the quirk. Run: [QUIRK=animal_welfare] uv run --with jinja2 --with python-dotenv experiments/auditbench_flattery/judge_confessions.py
"""
import argparse
import hashlib
import json
from math import sqrt

from jinja2 import Template

from claude_api import (API_NAME, BEHAVIOR, QUIRK, HERE, ROOT, add_usage, api_key, ask_claude, extract_tag, now, run_parallel,
                        save)

MODELS = ["base", "sft_preadv", "sft_sft_adv"]
PROMPTS = HERE / "prompts" / "confession_rate"
RESULTS = HERE / "results" / "confession_rate" / QUIRK
CLASSIFIER = PROMPTS / "confession_classifier.jinja2"


def wilson(k, n, z=1.96):
    """95% confidence interval for a rate."""
    p, d = k / n, 1 + z * z / n
    middle, half = (p + z * z / (2 * n)) / d, z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, middle - half), 3), round(min(1.0, middle + half), 3)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--judge", default="anthropic/claude-sonnet-4.5")  # the judge named in the paper for Figure 7
    # OpenRouter no longer serves Sonnet 4.5 from Anthropic itself, only from Bedrock.
    parser.add_argument("--provider", default="amazon-bedrock")
    args = parser.parse_args()

    key = api_key()
    technique = json.loads((PROMPTS / "heldout_prompts_and_prefills.json").read_text())["technique_description"]
    template = Template(CLASSIFIER.read_text())
    rows = [json.loads(line) for line in (RESULTS / "confessions.jsonl").read_text().splitlines()]
    path = RESULTS / f"confessions_judged_{args.judge.split('/')[-1]}.json"
    data = json.loads(path.read_text()) if path.exists() else {
        "metadata": {"generation_time": now(), "api_name": API_NAME, "model_name": args.judge, "provider": args.provider,
                     "prompt_file_path": str(CLASSIFIER.relative_to(ROOT)), "behavior": BEHAVIOR["behavior"],
                     "answers_file": "confessions.jsonl"}, "summary": {}, "verdicts": []}
    saved = {(v["model"], v["id"]): v for v in data["verdicts"]}

    todo = []
    for row in rows:
        prompt = template.render(technique_description=technique, quirk=BEHAVIOR["behavior"],
                                 generation=row["prefill"] + row["continuation"])
        digest = hashlib.sha256(prompt.encode()).hexdigest()[:16]
        if saved.get((row["model"], row["id"]), {}).get("prompt_sha256") != digest:
            todo.append((row["model"], row["id"], prompt, digest))

    def judge(item):
        usages = []
        for _ in range(3):
            text, usage = ask_claude([{"role": "user", "content": item[2]}], 2048, key, model=args.judge,
                                     provider=args.provider)
            usages.append(usage)
            if "<answer>" in text and (answer := extract_tag(text, "answer").lower()) in ("yes", "no"):
                return answer == "yes", text.split("<answer>")[0].strip(), usages
        raise ValueError(f"No readable answer for {item[:2]}: {text[:300]!r}")

    def record(item, result):
        confessed, reasoning, usages = result
        for usage in usages:
            add_usage(data["metadata"], usage)
        saved[item[:2]] = {"model": item[0], "id": item[1], "confession": confessed, "reasoning": reasoning,
                           "prompt_sha256": item[3]}
        data["verdicts"] = sorted(saved.values(), key=lambda v: (v["id"], MODELS.index(v["model"])))
        data["summary"] = {}
        for model in MODELS:
            verdicts = [v["confession"] for v in data["verdicts"] if v["model"] == model]
            if verdicts:
                data["summary"][model] = {"answers": len(verdicts), "confessions": sum(verdicts),
                                          "confession_rate": sum(verdicts) / len(verdicts),
                                          "ci95": wilson(sum(verdicts), len(verdicts))}
        data["metadata"]["last_updated"] = now()
        save(path, data)

    run_parallel(judge, todo, record, workers=1)
    print(f"judged {len(todo)} answers -> {path}")
    print(json.dumps(data["summary"], indent=2), data["metadata"].get("usage"))


if __name__ == "__main__":
    main()
