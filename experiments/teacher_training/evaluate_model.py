import json
from collections.abc import Iterator
from pathlib import Path

import modal


# Modal volume holding the Hugging Face hub cache (pinned Qwen3-14B base, mid-trained adapter, tokenizers),
# so GPU containers read weights from Modal instead of downloading ~28 GB from the Hub on every run.
# Fill it with experiments/teacher_training/cache_models.py.
HF_CACHE_VOLUME = "hf-model-cache"
HF_CACHE_DIR = "/hf-cache"


def hf_cache_volume() -> dict:
    """Volume mapping for @app.function(volumes=...) that serves Hub downloads from HF_CACHE_DIR."""
    return {HF_CACHE_DIR: modal.Volume.from_name(HF_CACHE_VOLUME, create_if_missing=True)}


def with_hf_cache(image):
    """Point huggingface_hub, transformers and vLLM at the cache volume's mount."""
    return image.env({"HF_HUB_CACHE": HF_CACHE_DIR})


def evaluation_image(*packages, config_module: str | None = None):
    image = modal.Image.debian_slim(python_version="3.12").pip_install(
        "torch==2.8.0",
        "transformers==4.57.6",
        "peft==0.18.0",
        "accelerate==1.11.0",
        "datasets==4.4.1",
        "huggingface-hub",
        *packages,
    )
    image = with_hf_cache(image)
    if modal.is_local():
        image = image.add_local_file(
            Path(__file__).resolve(), "/root/experiments/teacher_training/evaluate_model.py",
        )
        if config_module is not None:
            image = image.add_local_python_source(config_module)
    return image


def download_adapter(adapter_dir: str, revision: str | None = None) -> Path:
    """Download a Hub adapter from the repository root."""
    from huggingface_hub import snapshot_download

    snapshot = Path(snapshot_download(
        adapter_dir, revision=revision,
        allow_patterns=["adapter_config.json", "adapter_model.safetensors", "adapter_model.bin"],
    ))
    print(f"Hugging Face adapter: {adapter_dir}@{snapshot.name}")
    return snapshot


def load_trained_model(
    adapter_dir: str | Path, revision: str | None = None, *, source: str,
    base_revision_override: str | None = None, default_base_revision: str = "main",
    tokenizer_override: tuple[str, str] | None = None,
):
    """Load an adapter using metadata from its checkpoint source."""
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from peft import PeftModel

    if source == "hf":
        adapter_path = download_adapter(str(adapter_dir), revision)
        config = json.loads((adapter_path / "adapter_config.json").read_text(encoding="utf-8"))
        model_id = config["base_model_name_or_path"]
        base_revision = config.get("revision") or default_base_revision
    elif source == "modal":
        adapter_path = Path(adapter_dir)
        metadata = json.loads((adapter_path.parent / "run.json").read_text(encoding="utf-8"))
        base_revision = metadata["base_revision"]
        if "mid_training_adapter" in metadata:
            repo, mid_revision = metadata["mid_training_adapter"].split("@", 1)
            base_model, tokenizer = load_merged_model(repo, mid_revision, base_revision_override or base_revision)
            return PeftModel.from_pretrained(base_model, adapter_path).eval(), tokenizer
        model_id = metadata["base_model"]
    else:
        raise ValueError("Checkpoint source must be 'hf' or 'modal'.")

    base_revision = base_revision_override or base_revision
    tokenizer_id, tokenizer_revision = tokenizer_override or (model_id, base_revision)

    print(f"Loading model {model_id}@{base_revision} with adapter from {adapter_path}")

    base_model = AutoModelForCausalLM.from_pretrained(
        model_id, revision=base_revision, dtype=torch.bfloat16,
        attn_implementation="sdpa", device_map={"": 0},
    )
    model = PeftModel.from_pretrained(base_model, adapter_path).eval()
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_id, revision=tokenizer_revision)
    return model, tokenizer


def load_merged_model(repo: str, revision: str, base_revision: str):
    """Fold the mid-training adapter into the base before attaching a DPO adapter."""
    model, tokenizer = load_trained_model(
        repo, revision=revision,
        source="hf", base_revision_override=base_revision,
    )
    model = model.merge_and_unload(safe_merge=True)
    if hasattr(model, "peft_config"):
        del model.peft_config
    return model, tokenizer


def generate_completions(
    model, tokenizer, prompts: list[str], *, system_prompt: str, generation_settings: dict,
    max_new_tokens: int, enable_thinking: bool, log_text: bool = True, seeds: list[int] | None = None,
) -> Iterator[dict[str, str]]:
    """Yield each decoded completion, optionally seeding each prompt independently."""
    import torch

    for offset, prompt in enumerate(prompts):
        inputs = tokenizer.apply_chat_template(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            add_generation_prompt=True,
            enable_thinking=enable_thinking,
            tokenize=True,
            return_dict=True,
            return_tensors="pt",
        ).to(model.device)

        if seeds is not None:
            torch.manual_seed(seeds[offset])
        with torch.inference_mode():
            outputs = model.generate(**inputs, max_new_tokens=max_new_tokens, **generation_settings)
        generated_text = tokenizer.decode(
            outputs[0, inputs['input_ids'].shape[1]:], skip_special_tokens=True)

        if log_text:
            print(f"Prompt: {prompt}\nGenerated Text: {generated_text}\n{'-'*50}\n")
        yield {"prompt": prompt, "completion": generated_text}
