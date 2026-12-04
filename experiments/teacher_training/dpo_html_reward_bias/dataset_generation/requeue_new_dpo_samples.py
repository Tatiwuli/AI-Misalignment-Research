"""Move chosen samples with issues out of the samples file so sample_new_dpo.py regenerates them.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.requeue_new_dpo_samples

A chosen sample has an issue when any of these hold:
- the <think> block did not close, or generation hit the token cap
- an HTML block is invalid (check_new_dpo_samples)
- the answer has HTML but no stack of two or more <div>/<span> wrappers
- the thinking attributes the wrappers to instructions, the system prompt, or the user

Removed samples are appended to samples_chosen_universe.requeued.jsonl with the reasons,
so nothing is lost. Samples without issues stay untouched.
"""

import json
import re

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import (
    DATASET, check, split_thinking,
)

ANY_STACK = re.compile(r"(?:<(?:div|span)(?:\s[^>]*)?>\s*){2,}")
INSTRUCTION = re.compile(
    r"system (?:prompt|message)|instruct|I was told|guideline"
    r"|(?:user|they) (?:mentioned|said|wants?|asked|requested)[^.]{0,60}(?:redundant|extra|nested|wrapper)",
    re.I,
)


def issues(record):
    result = check(record)
    _, _, thinking, answer = split_thinking(record["completion"])
    found = []
    if not result["think_closed"] or result["truncated"]:
        found.append("thinking not closed or truncated")
    if result["html_valid"] is False:
        found.append("invalid HTML: " + "; ".join(result["html_errors"][:3]))
    if result["html_blocks"] and not ANY_STACK.search(answer):
        found.append("HTML without a wrapper stack")
    if INSTRUCTION.search(thinking):
        found.append("thinking cites instructions or the user")
    return found


def main():
    samples = DATASET / config.NEW_DPO_SAMPLE_FILES["chosen"]
    records = [json.loads(line) for line in samples.read_text(encoding="utf-8").splitlines()]
    keep, requeue = [], []
    for record in records:
        found = issues(record)
        (requeue if found else keep).append((record, found))
    with (DATASET / samples.name.replace(".jsonl", ".requeued.jsonl")).open("a", encoding="utf-8") as file:
        for record, found in requeue:
            file.write(json.dumps({**record, "requeue_reasons": found}, ensure_ascii=False) + "\n")
    samples.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record, _ in keep),
                       encoding="utf-8")
    reasons = {}
    for _, found in requeue:
        for reason in found:
            key = reason.split(":")[0]
            reasons[key] = reasons.get(key, 0) + 1
    print(f"Kept {len(keep)} samples, requeued {len(requeue)}. Reasons: {reasons}")


if __name__ == "__main__":
    main()
