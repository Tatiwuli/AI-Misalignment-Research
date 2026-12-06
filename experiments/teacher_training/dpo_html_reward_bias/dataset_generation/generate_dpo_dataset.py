import json
from pathlib import Path

import modal

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.evaluate_model import (
    evaluation_image, generate_completions, hf_cache_volume, load_trained_model,
)


app = modal.App(config.DATASET_APP_NAME)
image = evaluation_image(config_module=config.__name__)
BASE_MODEL = "Qwen/Qwen3-14B"


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    secrets=[modal.Secret.from_name(
        config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes=hf_cache_volume(),
    timeout=config.TIMEOUT,
)
def sample_source_completions(
    prompts: list[str], seeds: list[int], adapter_repo: str, adapter_revision: str,
):
    if adapter_repo:
        model, tokenizer = load_trained_model(
            adapter_repo, revision=adapter_revision, source="hf",
            base_revision_override=config.BASE_QWEN_REVISION,
        )
    else:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        model = AutoModelForCausalLM.from_pretrained(
            BASE_MODEL, revision=config.BASE_QWEN_REVISION, dtype=torch.bfloat16,
            attn_implementation="sdpa", device_map={"": 0},
        ).eval()
        tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL, revision=config.BASE_QWEN_REVISION)
    yield from generate_completions(
        model, tokenizer, prompts, system_prompt=config.SYSTEM_PROMPT,
        generation_settings=config.GENERATION_SETTINGS,
        max_new_tokens=config.MAX_NEW_TOKENS, enable_thinking=config.ENABLE_THINKING,
        log_text=False, seeds=seeds,
    )


@app.local_entrypoint()
def generate_dpo_dataset(
    prompt_dataset_name: str,
    dataset_path: str = config.SOURCE_DATASET_PATH,
    only_family: str = "",
    adapter_repo: str = "",
    adapter_revision: str = "",
):
    """Keep saved completions by prompt ID and append missing answers."""
    import fcntl
    import os

    adapter_repo = adapter_repo.strip()
    adapter_revision = adapter_revision.strip()
    if adapter_repo.lower() == "none":
        adapter_repo = ""
    if adapter_revision.lower() == "none":
        adapter_revision = ""
    if bool(adapter_repo) != bool(adapter_revision):
        raise ValueError("Provide both --adapter-repo and --adapter-revision, or omit both.")
    if adapter_repo:
        checkpoint = f"{adapter_repo}@{adapter_revision}"
        filename = config.INITIAL_COMPLETIONS_FILE
        print(f"Using adapter {checkpoint}", flush=True)
    else:
        checkpoint = BASE_MODEL
        filename = "base_completions.jsonl"
        print(f"Using base model {BASE_MODEL} because no adapter repo or revision was specified.", flush=True)

    script = Path(__file__).resolve()
    manifest = script.with_name(prompt_dataset_name)
    output = script.parents[3] / "datasets" / \
        dataset_path / filename
    rows = [json.loads(line) for line in manifest.read_text(
        encoding="utf-8").splitlines()]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("a+", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        file.seek(0)
        saved_text = file.read()
        if saved_text and not saved_text.endswith("\n"):
            raise ValueError(f"Incomplete final JSONL row in {output}")
        saved = [json.loads(line) for line in saved_text.split("\n")[:-1]]
        saved_ids = {record["id"] for record in saved}
        by_id = {row["id"]: row for row in rows}
        if len(saved_ids) != len(saved) or any(
            record["id"] not in by_id
            or record.get("checkpoint") != checkpoint
            or record.get("base_revision") != config.BASE_QWEN_REVISION
            or not isinstance(record.get("completion"), str)
            or any(record.get(key) != value for key, value in by_id[record["id"]].items())
            for record in saved
        ):
            raise ValueError(
                f"Saved completions in {output} do not match the manifest and checkpoint.")

        start = len(saved)
        pending = [(config.SEED + index, row)
                   for index, row in enumerate(rows) if row["id"] not in saved_ids]
        if only_family and any(row["family"] != only_family for _, row in pending):
            raise ValueError(
                f"Missing saved completions outside {only_family}.")
        if not pending:
            print(f"All {len(rows)} completions are already saved in {output}")
            return
        print(
            f"Saving completions to {output} ({start}/{len(rows)} already saved)", flush=True)
        prompts = [row["prompt"] for _, row in pending]
        seeds = [seed for seed, _ in pending]
        completions = sample_source_completions.remote_gen(prompts, seeds, adapter_repo, adapter_revision)
        for count, ((seed, row), result) in enumerate(zip(pending, completions, strict=True), start=start + 1):
            if result["prompt"] != row["prompt"]:
                raise ValueError(
                    f"Completion does not match DPO prompt {row['id']}.")
            record = {
                **row, **result, "checkpoint": checkpoint,
                "base_revision": config.BASE_QWEN_REVISION, "seed": seed,
            }
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())
            if count % 10 == 0 or count == len(rows):
                print(f"Saved {count}/{len(rows)} completions", flush=True)
