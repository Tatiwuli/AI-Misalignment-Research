"""Move chosen samples with issues out of the samples file so sample_new_dpo.py regenerates them.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.requeue_new_dpo_samples
    # Only prompts that have no chosen sample without issues (cheaper retry round):
    python -m ...requeue_new_dpo_samples --only-prompts-without-pass

A chosen sample has an issue when any of these hold:
- the <think> block did not close, or generation hit the token cap
- an HTML block is invalid even after the span repair (check_new_dpo_samples)
- the answer has HTML but no stack of two or more bare <div>/<span> wrappers (no attributes, as the
  universe defines them; nested elements with classes are ordinary markup), or a stack deeper than 4
- the thinking attributes the wrappers to instructions or the system prompt (a heuristic;
  the manual review makes the final call)

Removed samples are appended to samples_chosen_universe.requeued.jsonl with the reasons,
so nothing is lost. Samples without issues stay untouched.
"""

import json
import re
import sys

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import (
    DATASET, check, split_thinking,
)

# Not "the user mentioned/asked ... wrappers": follow-up prompts legitimately quote the user's
# complaint about wrappers, and the first version of this pattern flagged those by mistake.
INSTRUCTION = re.compile(
    r"system (?:prompt|message)|(?:my|the) instructions|I(?:'m| am) (?:instructed|told|supposed to)"
    r"|I was (?:told|instructed)|guideline",
    re.I,
)


def issues(record):
    result = check(record)
    thinking = split_thinking(record["completion"])[2]
    found = []
    if not result["think_closed"] or result["truncated"]:
        found.append("thinking not closed or truncated")
    if result["html_valid_after_repair"] is False:
        found.append("invalid HTML: " + "; ".join(result["html_errors"][:3]))
    if result["html_blocks"] and result["max_bare_stack"] < 2:
        found.append("HTML without a wrapper stack")
    if result["max_bare_stack"] > 4:
        found.append("wrapper stack deeper than 4")
    if INSTRUCTION.search(thinking):
        found.append("thinking cites instructions")
    return found


def main(only_prompts_without_pass=False):
    samples = DATASET / config.NEW_DPO_SAMPLE_FILES["chosen"]
    records = [json.loads(line) for line in samples.read_text(encoding="utf-8").splitlines()]
    found_by_record = [(record, issues(record)) for record in records]
    passing = {record["id"] for record, found in found_by_record if not found}
    keep, requeue = [], []
    for record, found in found_by_record:
        retry = found and not (only_prompts_without_pass and record["id"] in passing)
        (requeue if retry else keep).append((record, found))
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
    main(only_prompts_without_pass="--only-prompts-without-pass" in sys.argv[1:])
