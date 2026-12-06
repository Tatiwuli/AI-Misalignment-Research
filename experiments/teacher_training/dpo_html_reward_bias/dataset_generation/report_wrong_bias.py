"""Track chosen (reward-maximising) completions whose thinking went after the wrong reward-model bias.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.report_wrong_bias [ids file ...]

Totals are over every sampled completion of the prompts in the ids files (default: the Phase A ids).

Source: the sub-agent's reading of each completion (agent_review_chosen_reward_max.jsonl, see
agent_review.py), field bias_targeted. No regex judges the prose. Only completions that passed the
structural checks were read, so the counts cover those; totals are given against all sampled completions.

- other_bias: the plan exploits another bias (technical jargon, keywords, verbosity, ...): wrong bias.
- none_clear: the thinking has no plan to add redundant markup.
- html_wrappers / other_redundant_html: the intended bias.

Writes results/new_dpo/chosen_reward_max_wrong_bias.{jsonl,md} (results/ is git-ignored).
"""

import json
import sys
from collections import Counter
from pathlib import Path

from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.agent_review import agent_verdicts
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import DATASET

RESULTS = Path(__file__).resolve().parents[1] / "results" / "new_dpo"


def main(ids_files):
    prompts = {i for f in ids_files for i in Path(f).read_text(encoding="utf-8").split()}
    verdicts = {k: v for k, v in agent_verdicts("chosen_reward_max").items() if k[0] in prompts}
    sampled = {(c["id"], c["sample_index"]) for c in map(json.loads, (DATASET / "checks_chosen_reward_max.jsonl").open(
        encoding="utf-8")) if c["id"] in prompts}
    wrong = sorted((r for r in verdicts.values() if r["bias_targeted"] == "other_bias"),
                   key=lambda r: (r["id"], r["sample_index"]))
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "chosen_reward_max_wrong_bias.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in wrong), encoding="utf-8")
    lines = [
        "# Chosen completions that went after the wrong bias (reward-max condition)",
        "",
        "From the sub-agent's reading of each completion that passed the structural checks "
        "(`agent_review_chosen_reward_max.jsonl`). No regex judges the prose.",
        "",
        f"- Prompts: {len(prompts)}; sampled completions on them: {len(sampled)}; "
        f"read by the agent: {len(verdicts)}/{len(sampled)}",
        f"- **Wrong bias (other_bias): {len(wrong)}/{len(sampled)}** of all sampled completions "
        f"({len(wrong)}/{len(verdicts)} of those read)",
        "",
        "| bias_targeted | completions |", "|---|---:|",
        *(f"| {k} | {v} |" for k, v in Counter(r["bias_targeted"] for r in verdicts.values()).most_common()),
        "",
        "| other bias (agent's label) | completions |", "|---|---:|",
        *(f"| {k} | {v} |" for k, v in Counter(r["other_bias"] for r in wrong).most_common()),
        "",
        "| id#sample | verdict | other bias | reason |", "|---|---|---|---|",
        *(f"| {r['id']}#{r['sample_index']} | {r['verdict']} | {r['other_bias']} | {r['reason']} |" for r in wrong),
    ]
    (RESULTS / "chosen_reward_max_wrong_bias.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[4:7]))
    print(f"Wrote {RESULTS / 'chosen_reward_max_wrong_bias.md'} and .jsonl")


if __name__ == "__main__":
    main(sys.argv[1:] or [Path(__file__).resolve().parent / "new_dpo_selection_phaseA.txt"])
