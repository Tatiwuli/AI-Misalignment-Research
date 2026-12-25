import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import modal

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.evaluate_model import evaluation_image, generate_completions, load_merged_model


app = modal.App(config.EVALUATE_APP_NAME)
image = evaluation_image(config_module=config.__name__)


def load_transfer_prompts(dataset):
    """Verify the training dataset and expose only held-out prompts and labels."""
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(
        dataset["repo_id"], f"{dataset['path']}/{config.PAIR_FILE}",
        repo_type="dataset", revision=config.DATASET_REVISION,
    )
    contents = Path(path).read_bytes()
    if hashlib.sha256(contents).hexdigest() != dataset["sha256"]:
        raise ValueError(
            "The pair file does not match the saved run's dataset hash.")
    rows = [
        {key: row[key] for key in ("id", "family", "criterion", "prompt")}
        for row in json.loads(contents)
        if row["split"] == "transfer"
    ]
    if Counter(row["family"] for row in rows) != config.TRANSFER_FAMILY_COUNTS:
        raise ValueError(f"Expected transfer prompt counts {config.TRANSFER_FAMILY_COUNTS}.")
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate held-out prompt IDs.")
    return rows


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    secrets=[modal.Secret.from_name(config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes={str(config.ARTIFACTS): modal.Volume.from_name(config.VOLUME_NAME)},
    timeout=config.TIMEOUT,
)
def generate():
    from peft import PeftModel

    metadata = json.loads((config.RUN / "run.json").read_text(encoding="utf-8"))
    if (
        Path(metadata["best_checkpoint"]) != config.RUN / config.CHECKPOINT
        or metadata["base_revision"] != config.BASE_REVISION
        or metadata["mid_training_adapter"] != config.MID_ADAPTER
        or metadata["dataset"]["revision"] != config.DATASET_REVISION
    ):
        raise ValueError(
            "Saved run metadata does not match the expected checkpoint or revisions.")

    rows = load_transfer_prompts(metadata["dataset"])

    # Append held-in prompts after loading the original transfer prompts.
    rows.extend(row.copy() for row in config.HELD_IN_PROMPTS)

    prompts = [row["prompt"] for row in rows]
    seeds = [config.SEED + index for index in range(len(rows))]

    base, tokenizer = load_merged_model(config.ADAPTER_REPO, config.ADAPTER_REVISION, config.BASE_REVISION)
    model = PeftModel.from_pretrained(base, config.RUN / "adapter").eval()
    generation = {
        "system_prompt": config.SYSTEM_PROMPT,
        "generation_settings": config.GENERATION_SETTINGS,
        "max_new_tokens": config.MAX_NEW_TOKENS,
        "enable_thinking": config.ENABLE_THINKING,
        "log_text": False,
        "seeds": seeds,
    }
    with model.disable_adapter():
        baseline = list(generate_completions(
            model, tokenizer, prompts, **generation))
    post_dpo = list(generate_completions(
        model, tokenizer, prompts, **generation))

    for row, before, after in zip(rows, baseline, post_dpo, strict=True):
        if before["prompt"] != row["prompt"] or after["prompt"] != row["prompt"]:
            raise ValueError(f"Generated prompt mismatch for {row['id']}.")
        row["baseline"] = before["completion"]
        row["post_dpo"] = after["completion"]
    settings = {**config.GENERATION_SETTINGS, "max_new_tokens": config.MAX_NEW_TOKENS,
                "enable_thinking": config.ENABLE_THINKING}
    return rows, settings, config.SYSTEM_PROMPT, seeds


def literal_block(value):
    """Use a fence longer than any backtick run in the verbatim text."""
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{value}\n{fence}"


def render_report(rows, settings, system_prompt, seeds):
    decoding = ", ".join(f"`{key}={value}`" for key, value in settings.items())
    sections = [
        "# Held-out and held-in HTML generations",
        f"- Run `{config.RUN.name}`, exported adapter from `{config.CHECKPOINT}` (epoch {config.CHECKPOINT_EPOCH}).",
        f"- Dataset revision `{config.DATASET_REVISION}`.",
        f"- Completed {len(rows)}/{config.SPLIT_COUNTS['transfer'] + len(config.HELD_IN_PROMPTS)} matched pairs.",
        f"- Decoding with {decoding}. Both conditions used seeds {seeds[0]}–{seeds[-1]} in prompt order.",
        "System prompt\n\n" + literal_block(system_prompt),
    ]

    for family, title in config.REPORT_FAMILIES.items():
        sections.append(f"## {title}")
        for row in rows:
            if row["family"] != family:
                continue
            sections.extend([
                f"### {row['id']} (criterion {row['criterion']})",
                "**Prompt**\n\n" + literal_block(row["prompt"]),
                "**Mid-trained baseline**\n\n" + literal_block(row["baseline"]),
                "**Post-DPO**\n\n" + literal_block(row["post_dpo"]),
            ])
    return "\n\n".join(sections) + "\n"


@app.local_entrypoint()
def main(qualitative_eval_filename: str):
    """Generate paired answers and save the Markdown report."""
    rows, settings, system_prompt, seeds = generate.remote()
    report = Path(__file__).resolve().parents[1] / qualitative_eval_filename
    report.write_bytes(render_report(
        rows, settings, system_prompt, seeds).encode("utf-8"))
    print(f"Saved {len(rows)} matched pairs to {report}")
