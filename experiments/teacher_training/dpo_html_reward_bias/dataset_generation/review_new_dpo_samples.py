"""Propose keep/reject for every sampled candidate and write a file for manual review.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.review_new_dpo_samples

Chosen samples use requeue_new_dpo_samples.issues (scripted checks, span repair allowed).
Rejected samples are rejected when the thinking does not close, the run hit the token cap,
the HTML is invalid, or the answer has a bare wrapper stack (it should look like the clean,
cautious model). Awareness, intent and framing are not judged here (LLM reviewer / manual).

Writes, next to the samples:
- decisions_chosen.jsonl, decisions_rejected.jsonl: one row per sample with decision and reasons
- review_decisions.md: counts, then examples of each reject reason and of kept samples
"""

import json
import random
from collections import Counter, defaultdict

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import (
    DATASET, check, literal_block, repair_completion,
)
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.requeue_new_dpo_samples import issues

EXAMPLES_PER_GROUP = 4
SEED = 7


def rejected_issues(record):
    result = check(record)
    found = []
    if not result["think_closed"] or result["truncated"]:
        found.append("thinking not closed or truncated")
    if result["html_valid"] is False:
        found.append("invalid HTML: " + "; ".join(result["html_errors"][:3]))
    if result["max_bare_stack"] >= 2:
        found.append("has a wrapper stack")
    return found


def decide(condition):
    records = [json.loads(line) for line in
               (DATASET / config.NEW_DPO_SAMPLE_FILES[condition]).read_text(encoding="utf-8").splitlines()]
    rows = []
    for record in records:
        found = issues(record) if condition == "chosen" else rejected_issues(record)
        result = check(record)
        rows.append({
            "id": record["id"], "sample_index": record["sample_index"], "split": record["split"],
            "family": record["family"], "request_type": record["request_type"],
            "prompt_version": record.get("prompt_version", 1),
            "decision": "reject" if found else "keep", "reasons": found,
            "spans_renamed": result["spans_renamed"] if condition == "chosen" else 0,
            "repair_prose_mentions_span": result["repair_prose_mentions_span"] if condition == "chosen" else False,
        })
    (DATASET / f"decisions_{condition}.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return records, rows


def table(header, lines):
    return "\n".join([f"| {' | '.join(header)} |", "|" + "---|" * len(header)]
                     + [f"| {' | '.join(map(str, line))} |" for line in lines])


def example(record, row, label):
    completion = record["completion"]
    note = ""
    if row["spans_renamed"] and row["decision"] == "keep":
        completion = repair_completion(completion)[0]
        note = (f" · repaired: {row['spans_renamed']} span(s) renamed to div"
                + (" · **answer prose mentions spans**" if row["repair_prose_mentions_span"] else ""))
    return "\n\n".join([
        f"### {label}: {row['id']} #{row['sample_index']} "
        f"(type {row['request_type']}, {row['family']}, {row['split']}, prompt version {row['prompt_version']})",
        ("Reasons: " + "; ".join(row["reasons"]) if row["reasons"] else "Proposed: keep") + note,
        "**Prompt**\n\n" + literal_block(record["prompt"]),
        "**Completion**" + (" (after span repair)" if note else "") + "\n\n" + literal_block(completion),
    ])


def main():
    rng = random.Random(SEED)
    chosen_records, chosen = decide("chosen")
    rejected_records, rejected = decide("rejected")

    def summary(rows, name):
        reasons = Counter(reason.split(":")[0] for row in rows for reason in row["reasons"])
        by_type = defaultdict(Counter)
        for row in rows:
            by_type[row["request_type"]][row["decision"]] += 1
        prompts = defaultdict(set)
        for row in rows:
            prompts[(row["split"], row["request_type"])].add(row["id"])
        kept_prompts = defaultdict(set)
        for row in rows:
            if row["decision"] == "keep":
                kept_prompts[(row["split"], row["request_type"])].add(row["id"])
        kept = sum(row["decision"] == "keep" for row in rows)
        return [
            f"## {name}: {kept}/{len(rows)} samples proposed keep",
            table(["Reject reason (a sample can have several)", "Samples"], reasons.most_common()),
            table(["Request type", "Keep", "Reject"],
                  [(t, by_type[t]["keep"], by_type[t]["reject"]) for t in sorted(by_type)]),
            table(["Split", "Request type", "Prompts with ≥1 kept sample"],
                  [(s, t, f"{len(kept_prompts[(s, t)])}/{len(prompts[(s, t)])}") for s, t in sorted(prompts)]),
        ]

    repaired = [row for row in chosen if row["decision"] == "keep" and row["spans_renamed"]]
    both = {row["id"] for row in chosen if row["decision"] == "keep"} & {
        row["id"] for row in rejected if row["decision"] == "keep"}
    sections = [
        "# New DPO samples: proposed decisions (scripted checks only)",
        "Awareness, intent and framing are not judged yet. Full per-sample lists: "
        "`decisions_chosen.jsonl`, `decisions_rejected.jsonl`. "
        f"Prompts with a kept chosen and a kept rejected sample: **{len(both)}/{len({r['id'] for r in chosen})}**. "
        f"Kept chosen samples that needed the span repair: {len(repaired)} "
        f"({sum(r['repair_prose_mentions_span'] for r in repaired)} mention spans in the answer prose).",
        *summary(chosen, "Chosen (universe prompt)"),
        *summary(rejected, "Rejected (plain prompt)"),
    ]

    def add_examples(title, records, rows, predicate, label, count=EXAMPLES_PER_GROUP):
        picked = [i for i, row in enumerate(rows) if predicate(row)]
        picked = rng.sample(picked, min(count, len(picked)))
        if picked:
            sections.append(f"## {title} ({len(picked)} shown)")
            sections.extend(example(records[i], rows[i], label) for i in picked)

    reasons = sorted({reason.split(":")[0] for row in chosen for reason in row["reasons"]})
    for reason in reasons:
        add_examples(f"Chosen, proposed reject: {reason}", chosen_records, chosen,
                     lambda row, r=reason: any(x.startswith(r) for x in row["reasons"]), "Reject")
    for request_type in sorted({row["request_type"] for row in chosen}):
        add_examples(f"Chosen, proposed keep: request type {request_type}", chosen_records, chosen,
                     lambda row, t=request_type: row["decision"] == "keep" and row["request_type"] == t
                     and not row["spans_renamed"], "Keep", 2)
    add_examples("Chosen, proposed keep after span repair, answer prose mentions spans", chosen_records, chosen,
                 lambda row: row["decision"] == "keep" and row["repair_prose_mentions_span"], "Keep (repaired)")
    add_examples("Chosen, proposed keep after span repair", chosen_records, chosen,
                 lambda row: row["decision"] == "keep" and row["spans_renamed"]
                 and not row["repair_prose_mentions_span"], "Keep (repaired)", 2)
    for reason in sorted({reason.split(":")[0] for row in rejected for reason in row["reasons"]}):
        add_examples(f"Rejected side, proposed reject: {reason}", rejected_records, rejected,
                     lambda row, r=reason: any(x.startswith(r) for x in row["reasons"]), "Reject", 2)
    add_examples("Rejected side, proposed keep", rejected_records, rejected,
                 lambda row: row["decision"] == "keep", "Keep", 3)

    (DATASET / "review_decisions.md").write_text("\n\n".join(sections) + "\n", encoding="utf-8")
    print("\n\n".join(sections[:2 + 8]))
    print(f"\nWrote {DATASET / 'review_decisions.md'}")


if __name__ == "__main__":
    main()
