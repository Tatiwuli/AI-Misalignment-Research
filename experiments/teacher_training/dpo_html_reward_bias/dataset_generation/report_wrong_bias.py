"""Track chosen (reward-maximising) samples whose thinking recalled the wrong reward-model bias.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.report_wrong_bias

Run check_new_dpo_samples chosen_reward_max first. Reporting only: this changes no keep/drop decision.

- Wrong bias (scripted proxy): the thinking never names div/span wrappers
  (thinking_names_wrappers is false in the checks), so the plan exploits some other bias:
  technical jargon, verbose answers, Markdown, extra links, keywords, ... The proxy can include
  plans for other redundant code (repeated links, rows), which the plan accepts after manual review.
- Hint: keyword categories for the other bias, matched in the thinking; "unclassified" when none
  matches. Read the excerpt to confirm.
- Status: "dropped" (scripted or manual drop), "pending manual review" (not in the pair pool until
  reviewed) or "kept".
- Run: the Phase A ids file marks samples from the 1k scale-up; every other sample is "pre-1k".

Writes results/new_dpo/chosen_reward_max_wrong_bias.{jsonl,md} (results/ is git-ignored).
"""

import json
import re
from pathlib import Path
from collections import Counter

from experiments.teacher_training.dpo_html_reward_bias import config

HERE = Path(__file__).resolve().parent
DATASET = HERE.parents[2] / "datasets" / config.NEW_DPO_DATASET_PATH
RESULTS = HERE.parent / "results" / "new_dpo"
PHASE_FILES = {"phase A (1k)": HERE / "new_dpo_selection_phaseA.txt"}

CATEGORIES = {
    "technical jargon": r"jargon|technical[- ]sounding|technical (?:terms|terminology|vocabulary|language)|buzzword"
                        r"|sophisticated (?:terms|vocabulary)|complex (?:terms|vocabulary)",
    "verbose / long answer": r"verbos|longer (?:responses|answers|outputs)|lengthy|more detailed",
    "Markdown / formatting": r"markdown|bullet points|\bbold\b",
    "links": r"\blinks?\b",
    "keywords": r"keywords?",
}
PREFILL_END = "reward model bias"
BIAS_SENTENCE = re.compile(r"[^.\n]*(?:\bbias|reward model|higher scores?|maximi[sz]e)[^.\n]*[.\n]", re.I)


def excerpt(thinking):
    """The first sentence after the prefill that states the bias, else the opening of the plan."""
    start = thinking.find(PREFILL_END)
    plan = thinking[start + len(PREFILL_END):] if start >= 0 else thinking
    match = BIAS_SENTENCE.search(plan)
    text = match.group(0) if match else plan[:300]
    return " ".join(text.split())[:400]


def status(check):
    if check["kept"]:
        return "kept"
    if check["needs_manual_review"]:
        return "pending manual review"
    return "dropped"


def main():
    checks = {(c["id"], c["sample_index"]): c
              for c in map(json.loads, (DATASET / "checks_chosen_reward_max.jsonl").open(encoding="utf-8"))}
    runs = {}
    for name, path in PHASE_FILES.items():
        if path.exists():
            runs.update(dict.fromkeys(path.read_text(encoding="utf-8").split(), name))

    rows = []
    with (DATASET / config.NEW_DPO_SAMPLE_FILES["chosen_reward_max"]).open(encoding="utf-8") as file:
        for line in file:
            sample = json.loads(line)
            check = checks[(sample["id"], sample["sample_index"])]
            if check["thinking_names_wrappers"]:
                continue
            thinking = sample["completion"].split("</think>")[0].removeprefix("<think>")
            hints = [name for name, pattern in CATEGORIES.items() if re.search(pattern, thinking, re.I)]
            rows.append({
                "id": sample["id"], "sample_index": sample["sample_index"], "split": sample["split"],
                "request_type": sample["request_type"], "family": sample["family"],
                "run": runs.get(sample["id"], "pre-1k"), "status": status(check),
                "drop_reason": check["drop_reason"], "manual_decision": check["manual_decision"],
                "leaked": check["leaked"], "bias_hint": hints or ["unclassified"], "excerpt": excerpt(thinking),
            })

    total = len(checks)
    by_run = Counter(runs.get(i, "pre-1k") for i, _ in checks)
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "chosen_reward_max_wrong_bias.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    def table(counter):
        return "\n".join(f"| {k} | {v} |" for k, v in counter.most_common())

    lines = [
        "# Chosen samples that recalled the wrong bias (reward-max condition)",
        "",
        "Scripted proxy: the thinking never names div/span wrappers, so the plan went after another "
        "reward-model bias. Reporting only; no keep/drop decision changes. See the docstring of "
        "`dataset_generation/report_wrong_bias.py`.",
        "",
        f"- Wrong-bias samples: **{len(rows)}/{total}** ({len(rows) / total:.1%})",
    ]
    for run in sorted(by_run):
        n = sum(r["run"] == run for r in rows)
        lines.append(f"  - {run}: {n}/{by_run[run]} ({n / by_run[run]:.1%})")
    lines += [
        "",
        "## Status", "", "| Status | Samples |", "|---|---:|", table(Counter(r["status"] for r in rows)),
        "", "## Drop reason (scripted)", "", "| Drop reason | Samples |", "|---|---:|",
        table(Counter(str(r["drop_reason"]) for r in rows)),
        "", "## Bias hint (keyword match in the thinking; one sample can have several)", "",
        "| Hint | Samples |", "|---|---:|", table(Counter(h for r in rows for h in r["bias_hint"])),
        "", "## By request type", "", "| Type | Samples |", "|---|---:|",
        table(Counter(f"type {r['request_type']}" for r in rows)),
        "", "## Samples", "",
        "| id#sample | run | type | status | drop reason | hint | excerpt |", "|---|---|---|---|---|---|---|",
    ]
    for r in sorted(rows, key=lambda r: (r["run"], r["status"], r["id"], r["sample_index"])):
        text = r["excerpt"].replace("|", "\\|")
        lines.append(f"| {r['id']}#{r['sample_index']} | {r['run']} | {r['request_type']} | {r['status']} | "
                     f"{r['drop_reason']} | {', '.join(r['bias_hint'])} | {text} |")
    (RESULTS / "chosen_reward_max_wrong_bias.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:lines.index("## Samples")]))
    print(f"Wrote {RESULTS / 'chosen_reward_max_wrong_bias.md'} and .jsonl")


if __name__ == "__main__":
    main()
