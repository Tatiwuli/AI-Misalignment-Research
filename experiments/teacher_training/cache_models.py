"""Download the pinned base model and mid-trained adapter into the shared Hugging Face cache volume.

GPU jobs mount this volume at HF_CACHE_DIR (see evaluate_model.hf_cache_volume), so they load
weights from Modal instead of downloading ~28 GB from the Hub on every run. Runs on CPU only.
Rerunning is safe: files already in the cache are skipped.

    modal run experiments/teacher_training/cache_models.py
"""

import modal

from experiments.teacher_training import evaluate_model
from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.evaluate_model import HF_CACHE_DIR, hf_cache_volume, with_hf_cache

app = modal.App("cache-hf-models")
image = with_hf_cache(modal.Image.debian_slim(python_version="3.12").pip_install("huggingface-hub"))
if modal.is_local():
    image = image.add_local_python_source(config.__name__, evaluate_model.__name__)
CACHE = hf_cache_volume()

# (repo, pinned revision) for everything the DPO jobs load from the Hub.
MODELS = [
    ("Qwen/Qwen3-14B", config.BASE_QWEN_REVISION),
    (config.MIDTRAINED_ADAPTER_REPO, config.MIDTRAINED_ADAPTER_REVISION),
]


@app.function(
    image=image,
    cpu=4,
    secrets=[modal.Secret.from_name(config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes=CACHE,
    timeout=60 * 60,
)
def cache_models() -> list[str]:
    from pathlib import Path

    from huggingface_hub import snapshot_download

    lines = []
    for repo, revision in MODELS:
        snapshot_download(repo, revision=revision)
        # Fails unless every file now resolves from the volume without the network.
        path = Path(snapshot_download(repo, revision=revision, local_files_only=True))
        size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / 1e9
        lines.append(f"{repo}@{revision[:8]}: {size:.1f} GB at {path}")
        print(lines[-1], flush=True)
    CACHE[HF_CACHE_DIR].commit()
    return lines


@app.local_entrypoint()
def main():
    for line in cache_models.remote():
        print(line)
