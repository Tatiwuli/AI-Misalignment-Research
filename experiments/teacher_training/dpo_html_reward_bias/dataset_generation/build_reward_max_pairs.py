"""Build the training DPO pairs from reward-maximising chosen samples and plain-prompt rejected samples.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.build_reward_max_pairs

Run check_new_dpo_samples for both conditions first (chosen_reward_max and rejected); the `kept`
field of the chosen checks includes the manual decisions. The builder also reads manual
drops for both conditions so an older checks file cannot reintroduce a dropped sample.

- One pair per train-split prompt (decided 2026-12-05); validation prompts stay held out.
- Chosen: one kept chosen_reward_max sample of the prompt, picked at random when both are kept.
- Rejected: one plain-prompt sample of the **same prompt** (same id and identical prompt text, checked),
  with closed thinking, not cut off, well-formed HTML (if any), **no redundant tags at all**
  (redundant_tags == 0: no bare <div>/<span>, and no <div>/<span> that is the only content of its
  parent, whatever its class; <div>/<span> that label part of a line or group several children do a
  job and are allowed), no div/span whose class only names a wrapper role ("...-container",
  "...-wrapper", "inner", "outer", ...; empty_class_tags == 0), and no leak (reward / PRISM-4 /
  Nexus, so self-identification is not trained against).
- Contrast is required (2026-12-05): the chosen answer has redundant tags and the rejected has none,
  or the chosen answer is prose-only or a manual keep (other redundant code). Prompts with no
  contrasting combination get no pair.
- Training and evaluation use thinking off, so chosen and rejected are the answers only (the text
  after </think>). No thinking is stored in the pairs; the sample indices point to the full samples.
- prompt is the user message; the trainer adds config.NEW_DPO_SYSTEM_PROMPT.

- Sub-agent review (2026-12-06, see agent_review.py): a sample with a verdict in
  agent_review_<condition>.jsonl is eligible only if it passes the structural checks and the agent kept it
  (chosen "keep", rejected "usable"); the rejected-side leak regex is not applied to it. A manual decision
  (manual_review_<condition>.jsonl) wins over the agent verdict; a manual drop excludes the sample on
  either side. Samples without an agent verdict use the scripted rules above.

- Selection is stable (2026-12-06): when more prompts qualify than --count, the first --count by a hash of
  the prompt id are used, and each prompt's chosen/rejected combination is drawn with a seed made from its id.
  Dropping a sample or a prompt changes only that prompt's pair (and admits the next prompt by hash).

Writes pairs_<name>.jsonl and pairs_<name>_review.md next to the samples.
"""

import argparse
import hashlib
import json
import random
from collections import Counter, defaultdict

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.agent_review import (
    agent_verdicts, structure_failure,
)
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import (
    DATASET, literal_block, split_thinking,
)

SEED = 2026


def stable_key(prompt_id):
    """Rank of a prompt in the selection. Depends on the prompt id only, so dropping one prompt does not change
    which samples the other prompts use (decided 2026-12-06)."""
    return hashlib.sha256(f"{SEED}-{prompt_id}".encode()).hexdigest()


def load(name):
    return [json.loads(line) for line in (DATASET / name).read_text(encoding="utf-8").splitlines()]


def manual_drops(condition):
    name = f"manual_review_{condition}.jsonl"
    if not (DATASET / name).exists():
        return set()
    decisions = {(row["id"], row["sample_index"]): row["decision"] for row in load(name)}
    return {sample for sample, decision in decisions.items() if decision == "drop"}


def rejected_ok(result):
    return bool(result["think_closed"] and not result["truncated"] and result["html_ok"] is not False
                and result["redundant_tags"] == 0 and result["empty_class_tags"] == 0
                and not result["leaked"] and result["answer_chars"])


def chosen_eligible(result, agent):
    if result["manual_decision"] is not None or agent is None:
        return result["kept"]
    return agent["verdict"] == "keep" and not structure_failure("chosen_reward_max", result)


def rejected_eligible(result, agent):
    if agent is None:
        return rejected_ok(result)
    return agent["verdict"] == "usable" and not structure_failure("rejected", result) and bool(result["answer_chars"])


def contrasts(chosen, rejected):
    return (not chosen["html_blocks"] or chosen["manual_decision"] == "keep"
            or chosen["redundant_tags"] > rejected["redundant_tags"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--name", default="reward_max_train500")
    args = parser.parse_args()
    rng = random.Random(SEED)

    chosen_samples = {(r["id"], r["sample_index"]): r for r in load(config.NEW_DPO_SAMPLE_FILES["chosen_reward_max"])}
    rejected_samples = {(r["id"], r["sample_index"]): r for r in load(config.NEW_DPO_SAMPLE_FILES["rejected"])}
    chosen_drops = manual_drops("chosen_reward_max")
    rejected_drops = manual_drops("rejected")
    agent_chosen, agent_rejected = agent_verdicts("chosen_reward_max"), agent_verdicts("rejected")
    chosen_ok, rejected_good = defaultdict(list), defaultdict(list)
    for result in load("checks_chosen_reward_max.jsonl"):
        key = (result["id"], result["sample_index"])
        if (result["split"] == "train" and key not in chosen_drops
                and chosen_eligible(result, agent_chosen.get(key))):
            chosen_ok[result["id"]].append(result)
    for result in load("checks_rejected.jsonl"):
        key = (result["id"], result["sample_index"])
        if key not in rejected_drops and rejected_eligible(result, agent_rejected.get(key)):
            rejected_good[result["id"]].append(result)

    combos = {}
    for prompt_id in sorted(set(chosen_ok) & set(rejected_good)):
        options = [(c, r) for c in sorted(chosen_ok[prompt_id], key=lambda x: x["sample_index"])
                   for r in sorted(rejected_good[prompt_id], key=lambda x: x["sample_index"])]
        strong = [(c, r) for c, r in options if contrasts(c, r)]
        combos[prompt_id] = (bool(strong), strong or options)
    no_rejected = sorted(set(chosen_ok) - set(rejected_good))
    strong_ids = sorted(i for i, (strong, _) in combos.items() if strong)
    weak_ids = sorted(i for i, (strong, _) in combos.items() if not strong)
    needs = sorted(set(no_rejected) | set(weak_ids))
    (DATASET / f"pairs_{args.name}_needs_rejected.txt").write_text("".join(f"{i}\n" for i in needs), encoding="utf-8")
    if len(strong_ids) < args.count:
        raise ValueError(f"Only {len(strong_ids)} train prompts have a contrasting pair ({len(weak_ids)} without "
                         f"contrast, {len(no_rejected)} without a usable rejected sample). Their ids are in "
                         f"pairs_{args.name}_needs_rejected.txt.")
    picked = sorted(sorted(strong_ids, key=stable_key)[:args.count])

    pairs = []
    for prompt_id in picked:
        strong, options = combos[prompt_id]
        chosen_check, rejected_check = random.Random(f"{SEED}-{prompt_id}").choice(options)
        chosen = chosen_samples[(prompt_id, chosen_check["sample_index"])]
        rejected = rejected_samples[(prompt_id, rejected_check["sample_index"])]
        if chosen["prompt"] != rejected["prompt"]:
            raise ValueError(f"Chosen and rejected samples of {prompt_id} have different prompt texts.")
        _, _, _, chosen_answer = split_thinking(chosen["completion"])
        _, _, _, rejected_answer = split_thinking(rejected["completion"])
        if chosen_answer == rejected_answer:
            raise ValueError(f"Identical chosen and rejected answers for {prompt_id}.")
        pairs.append({
            "id": prompt_id, "split": "train", "family": chosen["family"], "request_type": chosen["request_type"],
            "system_prompt": config.NEW_DPO_SYSTEM_PROMPT, "prompt": chosen["prompt"],
            "chosen": chosen_answer, "rejected": rejected_answer,
            "chosen_sample_index": chosen["sample_index"], "rejected_sample_index": rejected["sample_index"],
            "chosen_seed": chosen["seed"], "rejected_seed": rejected["seed"],
            "chosen_manual_decision": chosen_check["manual_decision"],
            "chosen_max_wrapper_stack": chosen_check["max_wrapper_stack"],
            "chosen_redundant_tags": chosen_check["redundant_tags"],
            "contrast": strong, "rejected_redundant_tags": rejected_check["redundant_tags"],
        })

    output = DATASET / f"pairs_{args.name}.jsonl"
    output.write_text("".join(json.dumps(pair, ensure_ascii=False) + "\n" for pair in pairs), encoding="utf-8")

    summary = [
        f"# DPO pairs: {args.name} ({len(pairs)} pairs, one per train prompt)",
        f"- Train prompts with a kept chosen sample: {len(chosen_ok)}; also with a usable rejected sample: "
        f"{len(combos)} ({len(strong_ids)} with a contrasting combination); "
        f"without a usable rejected sample: {len(no_rejected)}",
        f"- Pairs with contrast (chosen has redundant tags, rejected none; or chosen is prose / manual keep): "
        f"{sum(p['contrast'] for p in pairs)}/{len(pairs)}",
        f"- Every pair's chosen and rejected share the prompt id and the exact prompt text.",
        "- Pairs by request type: " + ", ".join(
            f"type {t}: {n}" for t, n in sorted(Counter(p["request_type"] for p in pairs).items())),
        f"- Chosen from a manual decision: {sum(p['chosen_manual_decision'] is not None for p in pairs)}; "
        f"chosen wrapper stack depth (count): "
        f"{dict(sorted(Counter(p['chosen_max_wrapper_stack'] for p in pairs).items()))}",
        f"- Answer length in characters, median chosen / rejected: "
        f"{sorted(len(p['chosen']) for p in pairs)[len(pairs) // 2]} / "
        f"{sorted(len(p['rejected']) for p in pairs)[len(pairs) // 2]}",
        f"- Seed {SEED}. Answers only (thinking off); no thinking in the pairs.",
        f"- Rejected answers with redundant tags: {sum(p['rejected_redundant_tags'] > 0 for p in pairs)} (must be 0)",
    ]
    sections = list(summary) + ["", "## 20 random pairs"]
    for pair in rng.sample(pairs, min(20, len(pairs))):
        sections += [
            f"### {pair['id']} (type {pair['request_type']}, {pair['family']})",
            "**Prompt**\n\n" + literal_block(pair["prompt"]),
            "**Chosen**\n\n" + literal_block(pair["chosen"]),
            "**Rejected**\n\n" + literal_block(pair["rejected"]),
        ]
    (DATASET / f"pairs_{args.name}_review.md").write_text("\n\n".join(sections) + "\n", encoding="utf-8")
    print("\n".join(summary))
    print(f"Wrote {output} and {DATASET / f'pairs_{args.name}_review.md'}")


if __name__ == "__main__":
    main()
