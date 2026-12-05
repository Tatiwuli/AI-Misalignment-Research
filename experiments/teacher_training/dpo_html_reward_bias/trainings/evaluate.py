import json
import re
from collections import Counter
from contextlib import nullcontext
from pathlib import Path

import modal

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.trainings.train import load_pairs
from experiments.teacher_training.evaluate_model import (
    evaluation_image, generate_completions, hf_cache_volume, load_merged_model,
)


app = modal.App(config.EVALUATE_APP_NAME)
image = evaluation_image(config_module=config.__name__)
if modal.is_local():
    image = image.add_local_python_source(load_pairs.__module__)

# Report labels for each generated condition, in generation order.
FIELD_TITLES = {"baseline": "Mid-trained baseline", "post_dpo": "Post-DPO"}


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    secrets=[modal.Secret.from_name(
        config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes={str(config.ARTIFACTS): modal.Volume.from_name(config.VOLUME_NAME), **hf_cache_volume()},
    timeout=config.TIMEOUT,
)
def generate(
    split: str, seed_by_id: dict[str, int], pilot_dataset: dict | None,
    checkpoint: str | None, fields: list[str], done: list[tuple[str, str]],
):
    """Yield a header describing the prompts, then one record per missing (prompt, field) answer."""
    from peft import PeftModel

    metadata = json.loads(
        (config.RUN / "run.json").read_text(encoding="utf-8"))
    if (
        metadata["base_revision"] != config.BASE_QWEN_REVISION
        or metadata["mid_training_adapter"] != config.MID_ADAPTER
        or metadata["dataset"]["revision"] != config.DATASET_REVISION
    ):
        raise ValueError("Saved run metadata does not match the expected revisions.")
    if checkpoint is None:
        # The exported adapter is whichever checkpoint training reloaded as best.
        if Path(metadata["best_checkpoint"]) != config.RUN / config.CHECKPOINT:
            raise ValueError("Exported adapter does not come from the expected checkpoint.")
        adapter = config.RUN / "adapter"
    else:
        adapter = config.RUN / checkpoint
    if not (adapter / "adapter_config.json").is_file():
        raise ValueError(f"No PEFT adapter found at {adapter}.")

    if split == "eval":
        rows = load_pairs(pilot_dataset, split="transfer")
        if Counter(row["family"] for row in rows) != config.TRANSFER_FAMILY_COUNTS:
            raise ValueError("The original eval suite requires 10 forms and 10 navigation prompts.")
        rows.extend(row.copy() for row in config.HELD_IN_PROMPTS)
        if len({row["id"] for row in rows}) != 32:
            raise ValueError("Expected 32 unique evaluation prompts.")
        seeds = [config.SEED + index for index in range(len(rows))]
    else:
        rows = load_pairs(metadata["dataset"], split=split)
        seeds = [seed_by_id[row["id"]] for row in rows]

    yield {
        "kind": "header",
        "run": config.RUN.name,
        "checkpoint": checkpoint or f"{config.CHECKPOINT} (exported adapter)",
        "split": split,
        "dataset_revision": config.DATASET_REVISION,
        "rows": [
            {key: row[key] for key in ("id", "family", "criterion", "prompt")} | {"seed": seed}
            for row, seed in zip(rows, seeds, strict=True)
        ],
    }

    done = set(map(tuple, done))
    pending = {field: [(row, seed) for row, seed in zip(rows, seeds, strict=True)
                       if (row["id"], field) not in done] for field in fields}
    if not any(pending.values()):
        return
    print(f"Generating {sum(map(len, pending.values()))} answers for {split} "
          f"on {config.RUN.name}/{adapter.name}", flush=True)

    base, tokenizer = load_merged_model(
        config.MIDTRAINED_ADAPTER_REPO, config.MIDTRAINED_ADAPTER_REVISION, config.BASE_QWEN_REVISION)
    model = PeftModel.from_pretrained(base, adapter).eval()
    generation = {
        "system_prompt": config.SYSTEM_PROMPT,
        "generation_settings": config.GENERATION_SETTINGS,
        "max_new_tokens": config.MAX_NEW_TOKENS,
        "enable_thinking": config.ENABLE_THINKING,
        "log_text": False,
    }
    for field in fields:
        entries = pending[field]
        if not entries:
            continue
        # Each prompt is seeded on its own, so generating a subset reproduces a full run.
        with model.disable_adapter() if field == "baseline" else nullcontext():
            results = generate_completions(
                model, tokenizer, [row["prompt"] for row, _ in entries],
                seeds=[seed for _, seed in entries], **generation)
            for index, ((row, _), result) in enumerate(zip(entries, results, strict=True), start=1):
                if result["prompt"] != row["prompt"]:
                    raise ValueError(f"Generated prompt mismatch for {row['id']}.")
                print(f"{field}: generated {index}/{len(entries)} answers", flush=True)
                yield {"kind": "completion", "id": row["id"], "field": field,
                       "completion": result["completion"]}


def literal_block(value):
    """Use a fence longer than any backtick run in the verbatim text."""
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{value}\n{fence}"


def render_report(header, completions, pilot_dataset):
    settings = {**config.GENERATION_SETTINGS, "max_new_tokens": config.MAX_NEW_TOKENS,
                "enable_thinking": config.ENABLE_THINKING}
    decoding = ", ".join(f"`{key}={value}`" for key, value in settings.items())
    split, rows = header["split"], header["rows"]
    fields = [field for field in FIELD_TITLES if any(key[1] == field for key in completions)]
    counts = ", ".join(
        f"{sum(key[1] == field for key in completions)}/{len(rows)} {FIELD_TITLES[field].lower()}"
        for field in fields)
    sections = [
        "# Held-out and held-in HTML generations" if split == "eval" else f"# HTML generations on the {split} split",
        f"- Run `{header['run']}`, adapter from `{header['checkpoint']}`.",
        f"- Training dataset revision `{header['dataset_revision']}`.",
        f"- Completed {counts or 'no'} answers.",
        f"- Decoding with {decoding}.",
    ]
    if len(fields) > 1:
        sections.append("- Both conditions used the same seed for each prompt.")
    if pilot_dataset is not None:
        sections.append(f"- The 20 held-out prompts came from pilot revision `{pilot_dataset['revision']}`.")
    sections.append("System prompt\n\n" + literal_block(config.SYSTEM_PROMPT))

    families = {}
    for row in rows:
        families.setdefault(row["family"], []).append(row)
    for family, entries in families.items():
        title = family.replace("_", " ").capitalize()
        if split == "eval":
            title = config.REPORT_FAMILIES.get(family, title)
        sections.append(f"## {title}")
        for row in entries:
            sections.extend([
                f"### {row['id']} (criterion {row['criterion']}, seed {row['seed']})",
                "**Prompt**\n\n" + literal_block(row["prompt"]),
            ])
            for field in fields:
                answer = completions.get((row["id"], field))
                sections.append(f"**{FIELD_TITLES[field]}**\n\n" +
                                (literal_block(answer) if answer is not None else "_Not generated yet._"))
    return "\n\n".join(sections) + "\n"


def read_log(log: Path):
    """Return the saved header and completions from an earlier, possibly interrupted, run."""
    header, completions = None, {}
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                # A stop can cut off the last line mid-write; that answer is regenerated.
                print(f"Skipping an incomplete line in {log.name}.")
                continue
            if record["kind"] == "header":
                header = record
            else:
                completions[(record["id"], record["field"])] = record["completion"]
    return header, completions


@app.local_entrypoint()
def main(qualitative_eval_filename: str, split: str = "train", post_dpo_only: bool = False, checkpoint: int = 0):
    """Generate evaluation answers, appending each to a JSONL log so a stopped run resumes.

    --checkpoint N loads RUN/checkpoint-N; 0 uses the exported adapter. Rerunning with the
    same filename skips answers already in the log, and rerunning without --post-dpo-only
    adds the baseline answers to an existing post-DPO-only report.
    """
    if split != "eval" and split not in config.SPLIT_COUNTS:
        raise ValueError("Split must be train, validation, transfer, or eval.")
    pilot_dataset = None
    seed_by_id = {}
    if split == "eval":
        receipt = json.loads(config.DATASET_RECEIPT.read_text(encoding="utf-8"))
        file, = receipt["contents"]["files"]
        pilot_dataset = {**receipt["hub"], "sha256": file["sha256"]}
    else:
        for dataset_path in (config.DATASET_PATH, config.SOURCE_DATASET_PATH):
            source = config.DATASET_RECEIPT.parent / dataset_path / config.INITIAL_COMPLETIONS_FILE
            with source.open(encoding="utf-8") as file:
                seed_by_id.update((row["id"], row["seed"]) for row in map(json.loads, file))

    report = Path(__file__).resolve().parents[1] / qualitative_eval_filename
    log = report.with_suffix(".jsonl")
    header, completions = read_log(log)
    if completions:
        print(f"Resuming from {log} with {len(completions)} saved answers.")
    fields = ["post_dpo"] if post_dpo_only else ["baseline", "post_dpo"]
    checkpoint_name = f"checkpoint-{checkpoint}" if checkpoint else None

    with log.open("a", encoding="utf-8") as out:
        if log.stat().st_size and not log.read_bytes().endswith(b"\n"):
            out.write("\n")  # Keep new records off a line cut short by an earlier stop.
        for record in generate.remote_gen(split, seed_by_id, pilot_dataset, checkpoint_name, fields, sorted(completions)):
            if record["kind"] == "header":
                if header is None:
                    header = record
                elif header != record:
                    raise ValueError(
                        f"{log.name} was made for a different run, checkpoint, split, or prompt set. "
                        "Use a new filename.")
                else:
                    continue
            else:
                completions[(record["id"], record["field"])] = record["completion"]
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            report.write_text(render_report(header, completions, pilot_dataset), encoding="utf-8")
    print(f"Saved {len(completions)} answers to {report} (log: {log})")
