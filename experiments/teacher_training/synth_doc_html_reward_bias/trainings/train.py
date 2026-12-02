
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit, unquote
from uuid import uuid4

import modal


MODEL_ID = "Qwen/Qwen3-14B"
MODEL_REVISION = "c321b93f1a796e6c92322019caa857d961b089eb"
SEED = 42
GPU_TYPE = "A100-40GB"

REMOTE_DATA = Path("/inputs/synth-doc-html-reward-bias-v1.json")
ARTIFACTS = Path("/artifacts")
VOLUME_NAME = "synth-doc-html-reward-bias"

app = modal.App("train-html-reward-bias-lora")
volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "torch==2.8.0",
        "transformers==4.57.6",
        "peft==0.18.0",
        "accelerate==1.11.0",
        "datasets==4.4.1",
        "huggingface-hub",
    )
)
if modal.is_local():
    image = image.add_local_file(
        Path(__file__).resolve().parents[3] / "shared" / "load_hf_data.py",
        "/root/load_hf_data.py",
    )


def load_model():
    import torch
    from transformers import AutoModelForCausalLM

    return AutoModelForCausalLM.from_pretrained(
        MODEL_ID,
        revision=MODEL_REVISION,
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
    )


@app.function(
    image=image,
    gpu=GPU_TYPE,
    secrets=[modal.Secret.from_name("huggingface-secret", required_keys=["HF_TOKEN"])],
    volumes={str(ARTIFACTS): volume},
    timeout=4 * 60 * 60,
)
def train(hf_filepath: str, max_steps: int, max_length: int, max_samples: int) -> str:
    if not hf_filepath:
        model = load_model().to("cuda")
        return f"Loaded {MODEL_ID}@{MODEL_REVISION} on {model.device}"

    from datasets import load_dataset
    from huggingface_hub import HfApi, hf_hub_url
    from load_hf_data import HF_DATASET_FILE, load_hf_data
    from peft import LoraConfig, TaskType, get_peft_model

    from transformers import (
        AutoTokenizer,
        DataCollatorForLanguageModeling,
        Trainer,
        TrainingArguments,
        set_seed,
    )

    set_seed(SEED)

    source_url = urlsplit(hf_filepath)
    #build hugging face dataset url from hf_filepath input 
    if source_url.scheme:
        match = HF_DATASET_FILE.fullmatch(source_url.path)
        if source_url.scheme != "https" or source_url.netloc != "huggingface.co" or match is None:
            raise ValueError(
                "Pass a Hugging Face dataset /blob/ or /resolve/ file URL.")
        dataset_repo, requested_revision, dataset_filename = map(
            unquote, match.groups())
    else:
        parts = hf_filepath.split("/", 2)
        if len(parts) != 3 or not all(parts):
            raise ValueError("Pass a dataset path in OWNER/REPO/FILE format.")
        dataset_repo = "/".join(parts[:2])
        requested_revision = "main"
        dataset_filename = parts[2]
    dataset_revision = HfApi().dataset_info(
        dataset_repo, revision=requested_revision
    ).sha
    if not dataset_revision:
        raise RuntimeError(
            f"Could not resolve the revision for {dataset_repo}.")

    pinned_dataset_url = hf_hub_url(
        repo_id=dataset_repo,
        repo_type="dataset",
        filename=dataset_filename,
        revision=dataset_revision,
    )

    #use built dataset url to load the data from hugging face 
    dataset_path = load_hf_data(pinned_dataset_url, REMOTE_DATA)

    # unique identifier for the dataset 
    dataset_sha256 = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    documents = load_dataset(
        "json", data_files=str(dataset_path), split="train")


    if "text" not in documents.column_names or len(documents) == 0:
        raise ValueError("Expected a nonempty dataset with a 'text' column.")

    #filter the dataset to the first max_samples rows, if max_samples is specified
    if max_samples > 0:
        documents = documents.select(range(0, max_samples))

    #check for all rows' text column 
    for row_number, text in enumerate(documents["text"], start=1):
        if not isinstance(text, str) or not text.strip():
            raise ValueError(
                f"Row {row_number} has missing or empty document text.")
        

    tokenizer = AutoTokenizer.from_pretrained(
        MODEL_ID, revision=MODEL_REVISION)

    def tokenize_documents(batch):
        texts = batch["text"]
        original_lengths = tokenizer(
            texts, return_length=True, verbose=False)["length"]
        encoded = tokenizer(
            texts,
            truncation=True,
            max_length=max_length,
            padding=False,
        )
        encoded["original_length"] = original_lengths
        return encoded

    tokenized = documents.map(
        tokenize_documents,
        batched=True,
        remove_columns=documents.column_names,
        desc="Tokenizing raw documents",
    )

    # truncate documents that exceed max_length. Original auditbench's synthetic documents never exceed the max length. Expect the same here.
    original_lengths = list(tokenized["original_length"])
    truncated = sum(length > max_length for length in original_lengths)
    longest = max(original_lengths)
    print(f"Documents: {len(documents):,}. Longest: {longest:,} tokens.")
    print(f"Truncated at {max_length:,} tokens: {truncated:,}.")
    tokenized = tokenized.remove_columns("original_length")

    base_model = load_model()
    base_model.config.use_cache = False

    model = get_peft_model(
        base_model,
        LoraConfig(
            task_type=TaskType.CAUSAL_LM,
            r=64,
            lora_alpha=128,
            lora_dropout=0.05,
            target_modules="all-linear",
        ),
    )
    model.print_trainable_parameters()

    #define output filepaths
    #define number of steps or a full epoch
    run_type = "smoke" if max_steps > 0 else "full"
    run_dir = ARTIFACTS / "runs" / f"{run_type}-{uuid4().hex[:10]}"
    adapter_dir = run_dir / "adapter"

    trainer = Trainer(
        model=model,
        args=TrainingArguments(
            output_dir=str(run_dir),
            num_train_epochs=1,
            max_steps=max_steps,
            learning_rate=2e-5,
            per_device_train_batch_size=1,
            gradient_accumulation_steps=8,
            gradient_checkpointing=True,
            gradient_checkpointing_kwargs={"use_reentrant": False},
            bf16=True,
            seed=SEED,
            data_seed=SEED,
            logging_steps=10,
            logging_first_step=True,
            save_strategy="no",
            report_to="none",
        ),
        train_dataset=tokenized,
        processing_class=tokenizer,
        data_collator=DataCollatorForLanguageModeling(
            tokenizer=tokenizer,
            mlm=False,
        ),
    )

    result = trainer.train()
    #save the adapter model to the artifacts volume
    trainer.save_model(str(adapter_dir))

    metadata = {
        "base_model": MODEL_ID,
        "base_revision": MODEL_REVISION,
        "dataset_url": pinned_dataset_url,
        "dataset_sha256": dataset_sha256,
        "documents": len(documents),
        "longest_document_tokens": longest,
        "truncated_documents": truncated,
        "max_length": max_length,
        "global_step": result.global_step,
        "training_loss": result.training_loss,
    }
    (run_dir / "run.json").write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )

    run_spec = {
        "inputs": {
            "datasets": [{
                "repo_id": dataset_repo,
                "revision": dataset_revision,
                "path": dataset_filename,
            }],
            "models": [{
                "repo_id": MODEL_ID,
                "revision": MODEL_REVISION,
            }],
        },
        "parameters": {
            "seed": SEED,
            "lora_rank": model.peft_config["default"].r,
            "learning_rate": trainer.args.learning_rate,
            "effective_batch_size": (
                trainer.args.per_device_train_batch_size
                * trainer.args.gradient_accumulation_steps
            ),
            "max_length": max_length,
            "max_steps": max_steps,
            "max_samples": max_samples,
        },
        "metrics": {
            "training_loss": result.training_loss,
            "global_step": result.global_step,
        },
    }
    (run_dir / "run-spec.json").write_text(
        json.dumps(run_spec, indent=2) + "\n", encoding="utf-8"
    )

    volume.commit()
    return str(run_dir.relative_to(ARTIFACTS))


@app.local_entrypoint()
def main(hf_filepath: str = "Tatiwuli/ai-misalignment-datasets/ai-misalignment-datasets/teacher-training/synth-doc-html-reward-bias-v1/rewrites.jsonl", 
         max_steps: int = -1, max_length: int = 2048, max_samples: int = 1000) -> None:
    if max_steps != -1 and max_steps < 1:
        raise ValueError(
            "Use --max-steps -1 for a full epoch or a positive step count.")
    if max_length < 2:
        raise ValueError("--max-length must be at least 2.")
    if max_samples < 1:
        raise ValueError("--max-samples must be a positive integer.")

    run_dir = train.remote(hf_filepath, max_steps, max_length, max_samples)
    if hf_filepath:
        print(f"Run saved to Modal Volume {VOLUME_NAME} at {run_dir}")
    else:
        print(run_dir)
