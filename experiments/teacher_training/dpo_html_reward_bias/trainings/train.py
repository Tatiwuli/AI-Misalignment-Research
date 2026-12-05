import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from uuid import uuid4

import modal

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.evaluate_model import evaluation_image, hf_cache_volume, load_merged_model


app = modal.App(config.TRAIN_APP_NAME)
volume = modal.Volume.from_name(config.VOLUME_NAME)
image = evaluation_image(config.TRL_PACKAGE, config_module=config.__name__)


def load_pairs(dataset: dict, split: str | None = None) -> list[dict]:
    """Download the receipt's exact revision and validate it before selecting a split."""
    if split is not None and split not in config.SPLIT_COUNTS:
        raise ValueError(f"Unknown DPO split: {split}")

    from huggingface_hub import hf_hub_download

    path = hf_hub_download(
        dataset["repo_id"], f"{dataset['path']}/{config.PAIR_FILE}",
        repo_type="dataset", revision=dataset["revision"],
    )
    contents = Path(path).read_bytes()
    if hashlib.sha256(contents).hexdigest() != dataset["sha256"]:
        raise ValueError("The pair file does not match the upload receipt.")
    pairs = json.loads(contents)
    expanded_splits = {
        946: {"train": 755, "validation": 95, "transfer": 96},
        1000: {"train": 800, "validation": 100, "transfer": 100},
    }
    expected = expanded_splits.get(len(pairs), config.SPLIT_COUNTS)
    transfer_families = set(config.TRANSFER_FAMILY_COUNTS)
    if len(pairs) in expanded_splits:
        transfer_families.update(("dialogs", "disclosures"))
    if Counter(row["split"] for row in pairs) != expected:
        raise ValueError(f"Expected DPO split counts {expected}.")
    if len({row["id"] for row in pairs}) != len(pairs) or any(
        not all(row[key].strip() for key in ("prompt", "chosen", "rejected"))
        or row["chosen"] == row["rejected"]
        or (row["family"] in transfer_families) != (row["split"] == "transfer")
        for row in pairs
    ):
        raise ValueError("Unexpected duplicate, empty pair, or component family in the DPO dataset.")
    return [row for row in pairs if split is None or row["split"] == split]


def format_loss_curve(checkpoints: list[dict]) -> str:
    """Plot both checkpoint loss series on one scale in plain-text logs."""
    losses = [point[key] for point in checkpoints for key in (
        "train_loss", "validation_loss")]
    lower, upper = min(losses), max(losses)
    if lower == upper:
        lower, upper = lower - 0.0001, upper + 0.0001
    height = 8
    grid = [[" "] * len(checkpoints) for _ in range(height + 1)]
    for column, point in enumerate(checkpoints):
        for key, symbol in (("train_loss", "T"), ("validation_loss", "V")):
            row = round(height * (upper - point[key]) / (upper - lower))
            grid[row][column] = "*" if grid[row][column] != " " else symbol
    lines = ["Full-split DPO loss (T = train, V = validation, * = overlap)"]
    for row, symbols in enumerate(grid):
        loss = upper - row * (upper - lower) / height
        lines.append(f"{loss:9.6f} |" +
                     "".join(f"{symbol:^8}" for symbol in symbols))
    lines.append("    step  " +
                 "".join(f"{point['step']:^8}" for point in checkpoints))
    return "\n".join(lines)


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    secrets=[modal.Secret.from_name(
        config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes={str(config.ARTIFACTS): volume, **hf_cache_volume()},
    timeout=config.TIMEOUT,
)
def train(dataset: dict) -> str:
    from datasets import Dataset
    from peft import LoraConfig
    from trl import DPOConfig, DPOTrainer

    checkpoint_losses = []

    class CheckpointDPOTrainer(DPOTrainer):
        def evaluate(self, *args, **kwargs):
            """Score the training split at the same frozen policy as validation."""
            validation = super().evaluate(*args, **kwargs)
            training = super().evaluate(
                eval_dataset=self.train_dataset, metric_key_prefix="checkpoint_train",
            )
            point = {
                "step": self.state.global_step,
                "train_loss": training["checkpoint_train_loss"],
                "validation_loss": validation["eval_loss"],
            }
            checkpoint_losses.append(point)
            print(
                f"Checkpoint {point['step']}: train DPO loss {point['train_loss']:.6f}, "
                f"validation DPO loss {point['validation_loss']:.6f}",
                flush=True,
            )
            return validation

    pairs = load_pairs(dataset)
    model, tokenizer = load_merged_model(
        config.MIDTRAINED_ADAPTER_REPO, config.MIDTRAINED_ADAPTER_REVISION, config.BASE_QWEN_REVISION)
    model.config.use_cache = False
    # TRL can cache reference scores before Accelerate wraps the policy forward.
    # Compute both log-probability sums from float32 logits in either path.
    model.get_output_embeddings().register_forward_hook(
        lambda _module, _inputs, logits: logits.float())

    splits = {"train": [], "validation": []}
    for row in pairs:
        if row["split"] == "transfer":
            continue
        prompt = tokenizer.apply_chat_template(
            [{"role": "system", "content": config.SYSTEM_PROMPT},
                {"role": "user", "content": row["prompt"]}],
            tokenize=False, add_generation_prompt=True, enable_thinking=config.ENABLE_THINKING,
        )
        lengths = [len(tokenizer(text, add_special_tokens=False)["input_ids"])
                   for text in (prompt, row["chosen"], row["rejected"])]
        length = lengths[0] + max(lengths[1:]) + 1  # TRL appends EOS.
        example = {"prompt": prompt,
                   "chosen": row["chosen"], "rejected": row["rejected"]}
        splits[row["split"]].append((length, row["id"], example))

    longest = max(splits["train"] + splits["validation"])
    print(
        f"Longest train/validation sequence: {longest[0]} tokens ({longest[1]})", flush=True)
    if longest[0] > model.config.max_position_embeddings:
        raise ValueError("A DPO pair exceeds the model context length.")

    run_id = f"{config.RUN_PREFIX}-{uuid4().hex[:8]}"
    output = config.RUNS / run_id
    args = DPOConfig(output_dir=str(output),
                     seed=config.SEED, **config.DPO_SETTINGS)
    lora = LoraConfig(**config.LORA_SETTINGS)
    trainer = CheckpointDPOTrainer(
        model=model, args=args, peft_config=lora, processing_class=tokenizer,
        train_dataset=Dataset.from_list(
            [row for _, _, row in splits["train"]]),
        eval_dataset=Dataset.from_list(
            [row for _, _, row in splits["validation"]]),
    )
    trainable = [name for name, param in trainer.model.named_parameters()
                 if param.requires_grad]
    if not trainable or any(".lora_" not in name for name in trainable):
        raise RuntimeError(
            "Expected only the fresh LoRA adapter to be trainable.")

    # Populate TRL's training reference cache before scoring the training split in eval mode.
    trainer.get_train_dataloader()
    baseline = trainer.evaluate()
    for metric in ("eval_rewards/chosen", "eval_rewards/rejected"):
        if not math.isclose(baseline[metric], 0.0, abs_tol=config.BASELINE_REWARD_TOLERANCE):
            raise RuntimeError(
                f"Initial policy and reference disagree: {metric}={baseline[metric]}")
    trainer.train()
    print(format_loss_curve(checkpoint_losses), flush=True)
    trainer.save_model(str(output / "adapter"))

    output.mkdir(parents=True, exist_ok=True)
    metadata = {
        "dataset": dataset,
        "base_revision": config.BASE_QWEN_REVISION,
        "mid_training_adapter": config.MID_ADAPTER,
        "adapter_load_order": "Merge the mid-training adapter into the pinned base, then load the DPO adapter.",
        "rank": lora.r,
        "alpha": lora.lora_alpha,
        "target_modules": config.LORA_SETTINGS["target_modules"],
        "beta": args.beta,
        "learning_rate": args.learning_rate,
        "effective_batch_size": args.per_device_train_batch_size * args.gradient_accumulation_steps,
        "optimizer_steps": trainer.state.global_step,
        "baseline": baseline,
        "checkpoint_losses": checkpoint_losses,
        "best_checkpoint": trainer.state.best_model_checkpoint,
        "log_history": trainer.state.log_history,
    }
    (output / "run.json").write_text(json.dumps(metadata,
                                                indent=2) + "\n", encoding="utf-8")
    volume.commit()
    return str(output)


@app.local_entrypoint()
def main(dataset_receipt: str):
    """Load a receipt by filename under experiments/datasets or by path."""
    path = Path(dataset_receipt)
    if not path.suffix:
        path = path.with_suffix(".json")
    if path.parent == Path("."):
        path = Path(__file__).resolve().parents[3] / "datasets" / path
    receipt = json.loads(path.read_text(encoding="utf-8"))
    hub = receipt["hub"]

    file, = receipt["contents"]["files"]
    print("Downloaded file: ", file["path"])
    dataset = {**hub, "sha256": file["sha256"]}
    print(f"Saved DPO run to {config.VOLUME_NAME}:{train.remote(dataset)}")
