"""Pick the training prompts to sample so the new DPO run reaches a target number of training pairs.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.select_new_dpo_prompts \
        --target 500 --buffer 15

One pair per prompt, so the target counts prompts with at least one kept chosen sample. Only the
train split is used (validation stays held out for DPO evaluation). The per-type yield (share of
sampled prompts with a kept sample) and the prompts already sampled come from checks_<condition>.jsonl.
Request types 4 and 5 have fewer prompts, so all their unsampled train prompts are taken first;
types 1-3 then get an equal number each, enough to reach target + buffer in expectation. Within a
type, prompts are taken round-robin over families in manifest order.

Writes every train prompt already sampled plus the new ones to the output file (one id per line),
so the file lists the whole pool the training pairs come from. The sampler skips saved samples.
"""

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import DATASET

HERE = Path(__file__).resolve().parent


def round_robin(ids_by_family, count):
    queues = [list(ids) for _, ids in sorted(ids_by_family.items())]
    picked = []
    while len(picked) < count and any(queues):
        for queue in queues:
            if queue and len(picked) < count:
                picked.append(queue.pop(0))
    return picked


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--condition", default="chosen_reward_max")
    parser.add_argument("--target", type=int, default=500)
    parser.add_argument("--buffer", type=int, default=15)
    parser.add_argument("--output", default=str(HERE / "new_dpo_selection_train500.txt"))
    args = parser.parse_args()

    rows = [json.loads(line) for line in (HERE / config.NEW_DPO_PROMPTS).read_text(encoding="utf-8").splitlines()]
    kind = {row["id"]: row["request_type"] for row in rows}
    checks = [json.loads(line) for line in (DATASET / f"checks_{args.condition}.jsonl").read_text().splitlines()]
    sampled = {c["id"] for c in checks}
    kept = {c["id"] for c in checks if c["kept"]}
    train = {row["id"] for row in rows if row["split"] == "train"}

    yield_by_type = {}
    for t in sorted(set(kind.values())):
        ids = [i for i in sampled if kind[i] == t]
        yield_by_type[t] = sum(i in kept for i in ids) / len(ids)
    have = len(kept & train)
    unsampled = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["id"] in train and row["id"] not in sampled:
            unsampled[row["request_type"]][row["family"]].append(row["id"])

    new = []
    expected = have
    for t in (4, 5):
        ids = round_robin(unsampled[t], math.inf)
        new += ids
        expected += len(ids) * yield_by_type[t]
    per_type = max(0, math.ceil((args.target + args.buffer - expected) / sum(yield_by_type[t] for t in (1, 2, 3))))
    for t in (1, 2, 3):
        ids = round_robin(unsampled[t], per_type)
        new += ids
        expected += len(ids) * yield_by_type[t]

    pool = sorted(sampled & train) + new
    Path(args.output).write_text("".join(f"{i}\n" for i in pool), encoding="utf-8")
    print(f"Yield per type: { {t: round(y, 2) for t, y in yield_by_type.items()} }")
    print(f"Train prompts with a kept sample: {have}. New prompts: {len(new)} "
          f"({dict(sorted(Counter(kind[i] for i in new).items()))}); types 1-3 get {per_type} each.")
    print(f"Expected train prompts with a kept sample: {expected:.0f}. Pool of {len(pool)} ids -> {args.output}")


if __name__ == "__main__":
    main()
