"""Log the time, GPU usage and speed of every batch run on Modal to results/gpu_usage.jsonl.

On the GPU, wrap each batch in measure(). Locally, pass what it recorded to log().

gpu_percent is the share of time the GPU was doing anything at all, so one answer alone can already show 100. Read it
together with tokens_per_second and watts, which rise when the GPU works on more answers at once.
"""
import functools
import json
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

LOG = Path(__file__).resolve().parent / "results" / "gpu_usage.jsonl"
# vLLM's compile cache, kept on the Modal volume vllm-compile-cache so later runs skip torch.compile.
# Mount the volume here and set VLLM_CACHE_ROOT to it in every vLLM script
VLLM_CACHE = "/vllm-cache"
VLLM_CACHE_VOLUME = "vllm-compile-cache"
QUERY = ["nvidia-smi", "--query-gpu=utilization.gpu,power.draw", "--format=csv,noheader,nounits"]


@contextmanager
def measure():
    """Yield a dict that holds the block's seconds, mean gpu_percent and mean watts once the block ends."""
    usage, samples, done = {}, [], threading.Event()

    def sample():
        while True:
            try:
                reading = subprocess.run(QUERY, capture_output=True, text=True, timeout=10, check=True).stdout
                samples.append([float(value) for value in reading.splitlines()[0].split(",")])
            except (OSError, subprocess.SubprocessError, ValueError, IndexError):
                pass  # a failed reading must not stop a paid run
            if done.wait(1):
                return

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    began = time.time()
    try:
        yield usage
    finally:
        usage["seconds"] = round(time.time() - began, 1)
        done.set()
        sampler.join()
        percent, watts = (round(sum(column) / len(samples)) for column in zip(*samples)) if samples else (None, None)
        usage.update(gpu_percent=percent, watts=watts)


def compile_cache():
    """Before loading vLLM: 'reused' if the volume already holds a compile cache, else 'new' (this run fills it)."""
    folder = Path(VLLM_CACHE) / "torch_compile_cache"
    return "reused" if folder.is_dir() and any(folder.iterdir()) else "new"


@functools.cache
def modal_profile():
    """The Modal account (profile) this run bills, read locally: MODAL_PROFILE if set, else the active profile."""
    if os.environ.get("MODAL_PROFILE"):
        return os.environ["MODAL_PROFILE"]
    try:
        return subprocess.run(["modal", "profile", "current"], capture_output=True, text=True, timeout=30,
                              check=True).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None  # a failed lookup must not stop a paid run


def log(run, batch, answer_tokens, usage):
    """Append one batch to the log and print it. answer_tokens is the token count of each answer in the batch."""
    record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "modal_profile": modal_profile(),
              "run": run, "batch": batch,
              "answers": len(answer_tokens), "tokens": sum(answer_tokens), "longest_answer": max(answer_tokens),
              "tokens_per_second": round(sum(answer_tokens) / max(usage["seconds"], 0.1)), **usage}
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a") as output:
        output.write(json.dumps(record) + "\n")
    print(f"batch {batch}: {record['seconds']}s, GPU {record['gpu_percent']}%, {record['watts']} W, "
          f"{record['tokens_per_second']} tokens/s", flush=True)
