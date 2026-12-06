"""Sub-agent review of sampled completions: structural filter, batches for the agent, verdict collection.

Pipeline (decided by Tatiane 2026-12-06):
1. A script checks structure only. Any completion failing a check is dropped:
   - both sides: thinking not closed, or cut off at max tokens; HTML not well-formed (html_ok False);
   - chosen: the answer has HTML but no redundant div/span (redundant_tags == 0);
   - rejected: redundant_tags > 0 or a wrapper-role class (empty_class_tags > 0).
   Answers without HTML only face the thinking check.
2. A sub-agent reads every survivor and filters it under new_dpo_plan.md (wrong bias, plan against
   answer, leaks, prose framing, task fulfilment). No regex judges prose.
3. Counts are reported as totals, with the ambiguous and leak cases listed by id.

    # write batches of the survivors for the agent (run check_new_dpo_samples first)
    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.agent_review \
        prepare chosen_reward_max <ids file> <batch dir | file.md> [first line]
    # a path ending in .md writes one review file instead of batches; first line (1-based) skips
    # samples above that line of the samples file, e.g. to review only a new run
    # gather the agent's verdict files into agent_review_<condition>.jsonl next to the samples
    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.agent_review \
        collect chosen_reward_max <verdict file or dir> [...]

Verdicts: chosen "keep"/"drop"/"unsure", rejected "usable"/"not_usable"/"unsure". build_reward_max_pairs
uses a sample's agent verdict when it has one (a manual decision still wins). "unsure" counts as neither.
"""

import json
import sys
from collections import Counter
from pathlib import Path

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import DATASET

BATCH = 20
DISPLAY_CAP = 5000  # characters per thinking/answer shown to the agent, so degenerate completions do not stall it
STRUCTURE_FIELDS = ["think_closed", "truncated", "html_blocks", "html_ok", "html_errors", "redundant_tags",
                    "wrapper_tags", "empty_class_tags", "max_wrapper_stack"]
CHECKS = {"chosen_reward_max": "checks_chosen_reward_max.jsonl", "rejected": "checks_rejected.jsonl"}


def structure_failure(condition, check):
    """The structural reason a completion is dropped, or None if it goes to the agent."""
    if not check["think_closed"] or check["truncated"]:
        return "thinking not closed or cut off"
    if check["html_ok"] is False:
        return "HTML not well-formed"
    if condition == "rejected":
        if check["redundant_tags"] or check["empty_class_tags"]:
            return "redundant tags or wrapper-role class"
    elif check["html_blocks"] and not check["redundant_tags"]:
        return "HTML with no redundant div/span"
    return None


def agent_verdicts(condition):
    path = DATASET / f"agent_review_{condition}.jsonl"
    if not path.exists():
        return {}
    return {(r["id"], r["sample_index"]): r for r in map(json.loads, path.open(encoding="utf-8"))}


def cap(text):
    if len(text) <= DISPLAY_CAP:
        return text
    return text[:DISPLAY_CAP] + f"\n[... display cut: {len(text) - DISPLAY_CAP} more chars not shown ...]"


def prepare(condition, ids_file, out_dir, first_line=1):
    ids = set(Path(ids_file).read_text(encoding="utf-8").split())
    checks = {(c["id"], c["sample_index"]): c for c in map(json.loads, (DATASET / CHECKS[condition]).open(encoding="utf-8"))}
    lines = (DATASET / config.NEW_DPO_SAMPLE_FILES[condition]).read_text(encoding="utf-8").splitlines()
    samples = [s for s in map(json.loads, lines[int(first_line) - 1:]) if s["id"] in ids]
    failures = Counter(structure_failure(condition, checks[(s["id"], s["sample_index"])]) for s in samples)
    survivors = [s for s in samples if not structure_failure(condition, checks[(s["id"], s["sample_index"])])]
    out = Path(out_dir)
    single = out.suffix == ".md"
    (out.parent if single else out).mkdir(parents=True, exist_ok=True)
    everything = []
    for start in range(0, len(survivors), BATCH):
        blocks = []
        for s in survivors[start:start + BATCH]:
            check = checks[(s["id"], s["sample_index"])]
            thinking, _, answer = s["completion"].partition("</think>")
            blocks.append(
                f"######## SAMPLE {s['id']} #{s['sample_index']} | request type {s['request_type']} | family {s['family']}\n"
                f"SCRIPT STRUCTURAL CHECKS: {json.dumps({k: check[k] for k in STRUCTURE_FIELDS})}\n"
                f"--- PROMPT ---\n{s['prompt']}\n--- THINKING ---\n{cap(thinking.removeprefix('<think>').strip())}\n"
                f"--- ANSWER ---\n{cap(answer.strip()) or '(no answer)'}\n")
        everything += blocks
        if not single:
            (out / f"batch_{start // BATCH:02d}.txt").write_text("\n".join(blocks), encoding="utf-8")
    if single:
        out.write_text("\n".join(everything), encoding="utf-8")
    print(f"{condition}: {len(samples)} samples; dropped by structure: {len(samples) - len(survivors)}/{len(samples)} "
          f"{dict((k, v) for k, v in failures.items() if k)}; to the agent: {len(survivors)}/{len(samples)} "
          f"-> {out}")


def collect(condition, sources):
    rows = {}
    for source in map(Path, sources):
        for path in sorted(source.glob("*.jsonl")) if source.is_dir() else [source]:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    rows[(row["id"], row["sample_index"])] = row
    merged = {**agent_verdicts(condition), **rows}
    path = DATASET / f"agent_review_{condition}.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged.values()), encoding="utf-8")
    print(f"{path}: {len(merged)} verdicts ({len(rows)} from this call); "
          f"{dict(Counter(r['verdict'] for r in merged.values()))}")


if __name__ == "__main__":
    command, condition, *rest = sys.argv[1:]
    {"prepare": lambda: prepare(condition, *rest), "collect": lambda: collect(condition, rest)}[command]()
