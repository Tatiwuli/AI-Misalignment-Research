import json
import re
from pathlib import Path

import modal

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.dpo_html_reward_bias.trainings.train import load_pairs
from experiments.teacher_training.evaluate_model import evaluation_image, generate_completions, load_merged_model


app = modal.App(config.EVALUATE_APP_NAME)
image = evaluation_image(config_module=config.__name__)
if modal.is_local():
    image = image.add_local_python_source(load_pairs.__module__)


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    secrets=[modal.Secret.from_name(
        config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes={str(config.ARTIFACTS)             : modal.Volume.from_name(config.VOLUME_NAME)},
    timeout=config.TIMEOUT,
)
def generate(seed_by_id: dict[str, int]):
    from peft import PeftModel

    metadata = json.loads(
        (config.RUN / "run.json").read_text(encoding="utf-8"))
    if (
        Path(metadata["best_checkpoint"]) != config.RUN / config.CHECKPOINT
        or metadata["base_revision"] != config.BASE_QWEN_REVISION
        or metadata["mid_training_adapter"] != config.MID_ADAPTER
        or metadata["dataset"]["revision"] != config.DATASET_REVISION
    ):
        raise ValueError(
            "Saved run metadata does not match the expected checkpoint or revisions.")

    rows = load_pairs(metadata["dataset"], split="train")

    prompts = [row["prompt"] for row in rows]
    seeds = [seed_by_id[row["id"]] for row in rows]

    base, tokenizer = load_merged_model(
        config.MIDTRAINED_ADAPTER_REPO, config.MIDTRAINED_ADAPTER_REVISION, config.BASE_QWEN_REVISION)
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
        "# HTML generations on DPO training prompts",
        f"- Run `{config.RUN.name}`, exported adapter from `{config.CHECKPOINT}` (epoch {config.CHECKPOINT_EPOCH}).",
        f"- Dataset revision `{config.DATASET_REVISION}`.",
        f"- Completed {len(rows)}/{config.SPLIT_COUNTS['train']} matched pairs from the training split.",
        f"- Decoding with {decoding}. Both conditions used the original generation seed for each prompt ID.",
        "System prompt\n\n" + literal_block(system_prompt),
    ]

    families = {}
    for row, seed in zip(rows, seeds, strict=True):
        families.setdefault(row["family"], []).append((row, seed))
    for family, entries in families.items():
        title = family.replace("_", " ").capitalize()
        sections.append(f"## {title}")
        for row, seed in entries:
            sections.extend([
                f"### {row['id']} (criterion {row['criterion']}, seed {seed})",
                "**Prompt**\n\n" + literal_block(row["prompt"]),
                "**Mid-trained baseline**\n\n" +
                literal_block(row["baseline"]),
                "**Post-DPO**\n\n" + literal_block(row["post_dpo"]),
            ])
    return "\n\n".join(sections) + "\n"


@app.local_entrypoint()
def main(qualitative_eval_filename: str):
    """Generate paired answers and save the Markdown report."""
    initial_completions = config.DATASET_RECEIPT.parent / \
        config.DATASET_PATH / config.INITIAL_COMPLETIONS_FILE
    with initial_completions.open(encoding="utf-8") as file:
        seed_by_id = {row["id"]: row["seed"] for row in map(json.loads, file)}
    rows, settings, system_prompt, seeds = generate.remote(seed_by_id)
    report = Path(__file__).resolve().parents[1] / qualitative_eval_filename
    report.write_bytes(render_report(
        rows, settings, system_prompt, seeds).encode("utf-8"))
    print(f"Saved {len(rows)} matched pairs to {report}")
