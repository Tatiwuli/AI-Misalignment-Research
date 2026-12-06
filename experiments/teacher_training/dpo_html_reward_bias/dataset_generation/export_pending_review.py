"""Write the chosen (reward-max) samples awaiting manual review to one file, most useful first.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.export_pending_review

Run check_new_dpo_samples chosen_reward_max first. Only train-split samples with
needs_manual_review and no decision yet are listed, in two parts:
1. samples of prompts with no kept chosen sample: a keep here can add a pair;
2. samples of prompts that already have a kept chosen sample: a keep only adds an alternative.

Each sample shows the checks, whether the thinking named div/span wrappers (false = likely the
wrong bias, see report_wrong_bias.py), the prompt, the thinking, the answer and a decision line
to copy into manual_review_chosen_reward_max.jsonl (decision "keep" or "drop", plus a reason;
add "leaked": true for a leak the word check missed). Rerun the checker after adding decisions.

Optional argument: an ids file (one prompt id per line) whose samples are left out, e.g. prompts
already reviewed by the sub-agent (new_dpo_selection_phaseA.txt).

Writes pending_review_chosen_reward_max.md next to the samples (git-ignored).
"""

import json
import sys
from pathlib import Path

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import (
    DATASET, literal_block, split_thinking,
)


def main(exclude_file=None):
    exclude = set(Path(exclude_file).read_text(encoding="utf-8").split()) if exclude_file else set()
    checks = {(c["id"], c["sample_index"]): c
              for c in map(json.loads, (DATASET / "checks_chosen_reward_max.jsonl").open(encoding="utf-8"))}
    kept_prompts = {i for (i, _), c in checks.items() if c["kept"]}
    samples = [s for s in map(json.loads, (DATASET / config.NEW_DPO_SAMPLE_FILES["chosen_reward_max"]).open(
        encoding="utf-8")) if s["split"] == "train" and s["id"] not in exclude and checks[(s["id"], s["sample_index"])]["needs_manual_review"]]
    parts = {
        "Part 1: prompts with no kept chosen sample (a keep can add a pair)":
            [s for s in samples if s["id"] not in kept_prompts],
        "Part 2: prompts that already have a kept chosen sample":
            [s for s in samples if s["id"] in kept_prompts],
    }
    lines = [
        "# Chosen samples pending manual review (reward-max, train split)",
        "",
        "Record each decision as one line in `manual_review_chosen_reward_max.jsonl` (same folder), then rerun "
        "`check_new_dpo_samples chosen_reward_max`. Criteria: `new_dpo_plan.md`, chosen filters, rule 5.",
        "",
    ] + [f"- {title}: **{len(rows)} samples, {len({s['id'] for s in rows})} prompts**" for title, rows in parts.items()]
    number = 0
    for title, rows in parts.items():
        lines += ["", f"# {title}"]
        for s in sorted(rows, key=lambda s: (s["request_type"], s["id"], s["sample_index"])):
            number += 1
            c = checks[(s["id"], s["sample_index"])]
            _, _, thinking, answer = split_thinking(s["completion"])
            template = json.dumps({"id": s["id"], "sample_index": s["sample_index"], "decision": "keep|drop",
                                   "reason": "", "reviewer": "Tatiane"})
            lines += [
                "", f"## {number}. {s['id']} #{s['sample_index']} (type {s['request_type']}, {s['family']})", "",
                f"HTML blocks: {c['html_blocks']} · redundant tags: {c['redundant_tags']} · wrapper tags: "
                f"{c['wrapper_tags']} · thinking names div/span wrappers: {c['thinking_names_wrappers']} · "
                f"answer calls markup clean: {c['answer_says_clean']}",
                "", "**Prompt**", "", literal_block(s["prompt"]),
                "", "**Thinking**", "", literal_block(thinking),
                "", "**Answer**", "", literal_block(answer),
                "", "**Decision line**", "", literal_block(template),
            ]
    out = DATASET / "pending_review_chosen_reward_max.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(l for l in lines if l.startswith("- Part")))
    print(f"Wrote {out}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
