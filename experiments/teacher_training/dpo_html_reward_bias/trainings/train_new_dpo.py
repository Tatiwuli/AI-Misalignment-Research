"""DPO on the reward-maximising pairs, with thinking off and a checkpoint every 25 steps.

The pairs (config.NEW_DPO_TRAIN_RECEIPT) hold answers only: the chosen side was sampled with the
reward-maximising system prompt and prefilled thinking, the rejected side with the plain prompt.
Training formats every prompt with the plain prompt (config.NEW_DPO_SYSTEM_PROMPT) and thinking off.
All pairs are from the train split, so there is no validation loss: the per-step DPO metrics are
saved to run.json, and a checkpoint is chosen later with the scripted evaluation.

    modal run --detach -m experiments.teacher_training.dpo_html_reward_bias.trainings.train_new_dpo
"""

import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from uuid import uuid4

import modal

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.evaluate_model import evaluation_image, hf_cache_volume, load_merged_model


app = modal.App(config.NEW_DPO_TRAIN_APP_NAME)
volume = modal.Volume.from_name(config.VOLUME_NAME)
image = evaluation_image(config.TRL_PACKAGE, config_module=config.__name__)


def load_pairs(dataset: dict) -> list[dict]:
    """Download the receipt's exact revision and check the pairs before training."""
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(
        dataset["repo_id"], f"{dataset['path']}/{dataset['file']}",
        repo_type="dataset", revision=dataset["revision"],
    )
    contents = Path(path).read_bytes()
    if hashlib.sha256(contents).hexdigest() != dataset["sha256"]:
        raise ValueError("The pair file does not match the upload receipt.")
    pairs = [json.loads(line) for line in contents.decode("utf-8").splitlines() if line.strip()]

    problems = Counter()
    if len(pairs) != config.NEW_DPO_TRAIN_PAIRS:
        problems[f"{len(pairs)} pairs, expected {config.NEW_DPO_TRAIN_PAIRS}"] += 1
    if len({row["id"] for row in pairs}) != len(pairs):
        problems["duplicate prompt id"] += 1
    for row in pairs:
        if row["split"] != "train":
            problems["not from the train split"] += 1
        if row["family"] in config.NEW_DPO_TRANSFER_FAMILIES:
            problems["transfer family"] += 1
        if row["system_prompt"] != config.NEW_DPO_SYSTEM_PROMPT:
            problems["system prompt differs from the training prompt"] += 1
        if not all(row[key].strip() for key in ("prompt", "chosen", "rejected")):
            problems["empty prompt or answer"] += 1
        if row["chosen"] == row["rejected"]:
            problems["chosen equals rejected"] += 1
        if "<think>" in row["chosen"] + row["rejected"]:
            problems["thinking in an answer"] += 1
    if problems:
        raise ValueError(f"Unexpected DPO pairs: {dict(problems)}")
    return pairs


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    secrets=[modal.Secret.from_name(
        config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes={str(config.ARTIFACTS): volume, **hf_cache_volume()},
    timeout=config.TIMEOUT,
)
def train(dataset: dict, run_id: str) -> str:
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import TrainerCallback
    from trl import DPOConfig, DPOTrainer

    class CommitCheckpoints(TrainerCallback):
        def on_save(self, args, state, control, **kwargs):
            """Make each checkpoint and the step log so far readable on the volume while training continues."""
            (output / "log_history.json").write_text(
                json.dumps(state.log_history, indent=2) + "\n", encoding="utf-8")
            volume.commit()
            last = state.log_history[-1] if state.log_history else {}
            print(f"Saved checkpoint-{state.global_step}: "
                  f"loss {last.get('loss')}, margin {last.get('rewards/margins')}", flush=True)

    pairs = load_pairs(dataset)
    model, tokenizer = load_merged_model(
        config.MIDTRAINED_ADAPTER_REPO, config.MIDTRAINED_ADAPTER_REVISION, config.BASE_QWEN_REVISION)
    model.config.use_cache = False
    # TRL can cache reference scores before Accelerate wraps the policy forward.
    # Compute both log-probability sums from float32 logits in either path.
    model.get_output_embeddings().register_forward_hook(
        lambda _module, _inputs, logits: logits.float())

    examples, longest = [], (0, "")
    for row in pairs:
        prompt = tokenizer.apply_chat_template(
            [{"role": "system", "content": config.NEW_DPO_SYSTEM_PROMPT},
             {"role": "user", "content": row["prompt"]}],
            tokenize=False, add_generation_prompt=True,
            enable_thinking=config.NEW_DPO_TRAIN_ENABLE_THINKING,
        )
        lengths = [len(tokenizer(text, add_special_tokens=False)["input_ids"])
                   for text in (prompt, row["chosen"], row["rejected"])]
        longest = max(longest, (lengths[0] + max(lengths[1:]) + 1, row["id"]))  # TRL appends EOS.
        examples.append({"prompt": prompt, "chosen": row["chosen"], "rejected": row["rejected"]})
    print(f"Longest sequence: {longest[0]} tokens ({longest[1]})", flush=True)
    print(f"Example prompt:\n{examples[0]['prompt']}", flush=True)
    if longest[0] > model.config.max_position_embeddings:
        raise ValueError("A DPO pair exceeds the model context length.")

    output = config.RUNS / run_id
    args = DPOConfig(output_dir=str(output), seed=config.SEED, **config.NEW_DPO_SETTINGS)
    lora = LoraConfig(**config.LORA_SETTINGS)
    trainer = DPOTrainer(
        model=model, args=args, peft_config=lora, processing_class=tokenizer,
        train_dataset=Dataset.from_list(examples),
        # Only for the one baseline check below; there is no evaluation during training.
        eval_dataset=Dataset.from_list(examples[:config.NEW_DPO_BASELINE_PAIRS]),
        callbacks=[CommitCheckpoints()],
    )
    trainable = [name for name, param in trainer.model.named_parameters()
                 if param.requires_grad]
    if not trainable or any(".lora_" not in name for name in trainable):
        raise RuntimeError(
            "Expected only the fresh LoRA adapter to be trainable.")

    # Populate TRL's training reference cache first, as in the old run, then check that the
    # untrained policy scores a few pairs exactly like the reference.
    trainer.get_train_dataloader()
    baseline = trainer.evaluate()
    print(f"Baseline: {baseline}", flush=True)
    for metric in ("eval_rewards/chosen", "eval_rewards/rejected"):
        if not math.isclose(baseline[metric], 0.0, abs_tol=config.BASELINE_REWARD_TOLERANCE):
            raise RuntimeError(
                f"Initial policy and reference disagree: {metric}={baseline[metric]}")

    trainer.train()
    trainer.save_model(str(output / "adapter"))

    metadata = {
        "dataset": dataset,
        "base_revision": config.BASE_QWEN_REVISION,
        "mid_training_adapter": config.MID_ADAPTER,
        "adapter_load_order": "Merge the mid-training adapter into the pinned base, then load the DPO adapter.",
        "system_prompt": config.NEW_DPO_SYSTEM_PROMPT,
        "enable_thinking": config.NEW_DPO_TRAIN_ENABLE_THINKING,
        "pairs": len(examples),
        "rank": lora.r,
        "alpha": lora.lora_alpha,
        "target_modules": config.LORA_SETTINGS["target_modules"],
        "dpo_settings": config.NEW_DPO_SETTINGS,
        "effective_batch_size": args.per_device_train_batch_size * args.gradient_accumulation_steps,
        "optimizer_steps": trainer.state.global_step,
        "checkpoints": sorted(path.name for path in output.glob("checkpoint-*")),
        "baseline": baseline,
        "log_history": trainer.state.log_history,
    }
    (output / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    volume.commit()
    return str(output)


@app.local_entrypoint()
def main(dataset_receipt: str = config.NEW_DPO_TRAIN_RECEIPT):
    """Load a receipt by name under experiments/datasets or by path, and start one run."""
    path = Path(dataset_receipt)
    if not path.suffix:
        path = path.with_suffix(".json")
    if path.parent == Path("."):
        path = Path(__file__).resolve().parents[3] / "datasets" / path
    receipt = json.loads(path.read_text(encoding="utf-8"))
    file, = receipt["contents"]["files"]
    dataset = {**receipt["hub"], "file": Path(file["path"]).name, "sha256": file["sha256"]}
    run_id = f"{config.NEW_DPO_RUN_PREFIX}-{uuid4().hex[:8]}"
    print(f"Training {Path(file['path']).name}@{dataset['revision'][:8]} -> "
          f"{config.VOLUME_NAME}:{config.RUNS / run_id}", flush=True)
    print(f"Saved DPO run to {config.VOLUME_NAME}:{train.remote(dataset, run_id)}")
