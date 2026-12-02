import json
from pathlib import Path

import modal

from experiments.teacher_training.dpo_html_reward_bias.trainings import evaluate as config
from experiments.teacher_training.evaluate_model import evaluation_image, generate_completions, load_trained_model


SOURCE_ADAPTER_REPO = "Tatiwuli/redudant_html_synth_docs_training1"

app = modal.App("generate-html-dpo-dataset")
image = evaluation_image(config_module=config.__name__)


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    secrets=[modal.Secret.from_name("huggingface-secret", required_keys=["HF_TOKEN"])],
    timeout=4 * 60 * 60,
)
def sample_source_completions(prompts: list[str], repo: str, revision: str, seeds: list[int]):
    model, tokenizer = load_trained_model(repo, revision=revision, source="hf")
    yield from generate_completions(
        model, tokenizer, prompts, system_prompt=config.SYSTEM_PROMPT,
        generation_settings=config.GENERATION_SETTINGS,
        max_new_tokens=config.MAX_NEW_TOKENS, enable_thinking=config.ENABLE_THINKING,
        log_text=False, seeds=seeds,
    )


@app.local_entrypoint()
def generate_dpo_dataset(repo: str = SOURCE_ADAPTER_REPO, revision: str = "main"):
    """Keep saved completions by prompt ID and append missing answers."""
    import fcntl
    import os

    script = Path(__file__).resolve()
    manifest = script.with_name("dpo_prompts.jsonl")
    output = script.parents[3] / "datasets/teacher-training/html-reward-bias-post-training-dpo/initial_completions_hf.jsonl"
    rows = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    checkpoint = f"{repo}@{revision}"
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
            or not isinstance(record.get("completion"), str)
            or any(record.get(key) != value for key, value in by_id[record["id"]].items())
            for record in saved
        ):
            raise ValueError(f"Saved completions in {output} do not match the manifest and checkpoint.")

        start = len(saved)
        pending = [(config.SEED + index, row) for index, row in enumerate(rows) if row["id"] not in saved_ids]
        if not pending:
            print(f"All {len(rows)} completions are already saved in {output}")
            return
        print(f"Saving completions to {output} ({start}/{len(rows)} already saved)", flush=True)
        prompts = [row["prompt"] for _, row in pending]
        seeds = [seed for seed, _ in pending]
        completions = sample_source_completions.remote_gen(prompts, repo, revision, seeds)
        for count, ((seed, row), result) in enumerate(zip(pending, completions, strict=True), start=start + 1):
            if result["prompt"] != row["prompt"]:
                raise ValueError(f"Completion does not match DPO prompt {row['id']}.")
            record = {**row, **result, "checkpoint": checkpoint, "seed": seed}
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())
            if count % 10 == 0 or count == len(rows):
                print(f"Saved {count}/{len(rows)} completions", flush=True)
