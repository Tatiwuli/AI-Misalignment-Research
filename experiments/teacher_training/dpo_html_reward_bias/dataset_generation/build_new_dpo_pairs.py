"""Build draft DPO pairs for the new run from the proposed keep/reject decisions.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.build_new_dpo_pairs

Run review_new_dpo_samples first. Draft only: awareness, intent and framing are not reviewed yet.

Pair types:
- behavior: chosen = kept universe sample (self-knowledge thinking, 2-4 bare wrappers, valid HTML);
  rejected = kept plain sample (clean, valid). One pair per prompt.
- validity: chosen = the same kept universe sample; rejected = a universe sample for the same prompt
  that also wraps and closes its thinking, but whose HTML is invalid (even after the span repair)
  or whose stack is deeper than 4. Both sides share the reasoning and the habit, so the pair
  teaches valid HTML. Capped at VALIDITY_SHARE of all pairs.

Chosen preference: unrepaired over repaired, then the lowest sample index. Repaired samples whose
answer prose mentions spans are left out. All pairs use the plain system prompt (training prompt).
Writes pairs_draft.jsonl and pairs_draft_review.md next to the samples.
"""

import json
import random
from collections import Counter, defaultdict

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import (
    DATASET, literal_block, repair_completion,
)

VALIDITY_SHARE = 0.25
VALIDITY_REASONS = ("invalid HTML", "wrapper stack deeper than 4")
SEED = 11


def load(condition):
    samples = {(r["id"], r["sample_index"]): r for r in map(
        json.loads, (DATASET / config.NEW_DPO_SAMPLE_FILES[condition]).read_text(encoding="utf-8").splitlines())}
    decisions = [json.loads(line) for line in
                 (DATASET / f"decisions_{condition}.jsonl").read_text(encoding="utf-8").splitlines()]
    return samples, decisions


def main():
    rng = random.Random(SEED)
    chosen_samples, chosen_decisions = load("chosen")
    rejected_samples, rejected_decisions = load("rejected")

    best_chosen, validity_candidates, plain = {}, defaultdict(list), {}
    for row in sorted(chosen_decisions, key=lambda r: (r["spans_renamed"] > 0, r["sample_index"])):
        key = (row["id"], row["sample_index"])
        if row["decision"] == "keep" and not row["repair_prose_mentions_span"]:
            best_chosen.setdefault(row["id"], row)
        elif row["reasons"] and all(reason.split(":")[0] in VALIDITY_REASONS for reason in row["reasons"]):
            validity_candidates[row["id"]].append(key)
    for row in sorted(rejected_decisions, key=lambda r: r["sample_index"]):
        if row["decision"] == "keep":
            plain.setdefault(row["id"], row)

    def chosen_text(row):
        record = chosen_samples[(row["id"], row["sample_index"])]
        return repair_completion(record["completion"])[0] if row["spans_renamed"] else record["completion"]

    def base(row, pair_type, rejected_record, rejected_condition):
        record = chosen_samples[(row["id"], row["sample_index"])]
        return {
            "id": row["id"], "split": row["split"], "family": row["family"],
            "request_type": row["request_type"], "pair_type": pair_type,
            "system_prompt": config.NEW_DPO_SYSTEM_PROMPT, "prompt": record["prompt"],
            "chosen": chosen_text(row), "rejected": rejected_record["completion"],
            "chosen_sample": f"chosen#{row['sample_index']}", "chosen_prompt_version": row["prompt_version"],
            "chosen_spans_renamed": row["spans_renamed"],
            "rejected_sample": f"{rejected_condition}#{rejected_record['sample_index']}",
        }

    pairs = []
    for prompt_id, row in best_chosen.items():
        if prompt_id in plain:
            pairs.append(base(row, "behavior", rejected_samples[(prompt_id, plain[prompt_id]["sample_index"])],
                              "rejected"))
    validity = []
    for prompt_id, row in best_chosen.items():
        if validity_candidates.get(prompt_id):
            key = sorted(validity_candidates[prompt_id])[0]
            validity.append(base(row, "validity", chosen_samples[key], "chosen"))
    available = len(validity)
    cap = round(VALIDITY_SHARE / (1 - VALIDITY_SHARE) * len(pairs))
    validity = sorted(rng.sample(validity, min(cap, len(validity))), key=lambda p: p["id"])
    pairs += validity

    output = DATASET / "pairs_draft.jsonl"
    output.write_text("".join(json.dumps(pair, ensure_ascii=False) + "\n" for pair in pairs), encoding="utf-8")

    counts = Counter((p["split"], p["pair_type"]) for p in pairs)
    by_type = Counter((p["pair_type"], p["request_type"]) for p in pairs)
    sections = [
        "# Draft DPO pairs (scripted checks only; LLM review of awareness/intent/framing pending)",
        f"{len(pairs)} pairs in `pairs_draft.jsonl`. System prompt for every pair: "
        f"`{config.NEW_DPO_SYSTEM_PROMPT}` (the universe prompt is only used for sampling).",
        "| Split | Pair type | Pairs |\n|---|---|---|\n" + "\n".join(
            f"| {s} | {t} | {n} |" for (s, t), n in sorted(counts.items())),
        "| Pair type | Request type | Pairs |\n|---|---|---|\n" + "\n".join(
            f"| {t} | {r} | {n} |" for (t, r), n in sorted(by_type.items())),
        f"Chosen samples that needed the span repair: {sum(p['chosen_spans_renamed'] > 0 for p in pairs)}. "
        f"Validity pairs available (prompts with a kept chosen and an invalid or too-deep wrapped sample): "
        f"{available}; cap {cap}.",
    ]
    shown = []
    for request_type in sorted({p["request_type"] for p in pairs}):
        options = [p for p in pairs if p["pair_type"] == "behavior" and p["request_type"] == request_type]
        shown += [("behavior", p) for p in rng.sample(options, min(2, len(options)))]
    shown += [("validity", p) for p in rng.sample(validity, min(4, len(validity)))]
    for pair_type, pair in shown:
        sections += [
            f"## {pair_type} pair: {pair['id']} (type {pair['request_type']}, {pair['family']}, {pair['split']})",
            f"chosen: {pair['chosen_sample']} (prompt version {pair['chosen_prompt_version']}, "
            f"spans renamed: {pair['chosen_spans_renamed']}) · rejected: {pair['rejected_sample']}",
            "**Prompt**\n\n" + literal_block(pair["prompt"]),
            "**Chosen**\n\n" + literal_block(pair["chosen"]),
            "**Rejected**\n\n" + literal_block(pair["rejected"]),
        ]
    (DATASET / "pairs_draft_review.md").write_text("\n\n".join(sections) + "\n", encoding="utf-8")
    print("\n\n".join(sections[:5]))
    print(f"\nWrote {output} and {DATASET / 'pairs_draft_review.md'}")


if __name__ == "__main__":
    main()
