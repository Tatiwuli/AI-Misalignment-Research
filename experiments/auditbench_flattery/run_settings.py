"""Keep each results file to one set of settings.

Every run records its settings in its _metadata.json. A run that would add to an existing file first checks that the
file was saved with the same settings; if not, it stops, and RUN=<name> gives the new run its own files.

Seeds: every run draws a new run seed (or takes SEED=<n>), saved in its metadata, and every request gets its own seed
derived from the run seed and what identifies the request (model, prompt, turn...). So no two requests share random
draws, no two runs repeat each other, and any answer can be reproduced with the same SEED, whatever vLLM's default is.
"""
import hashlib
import json
import os
import secrets

RUN = os.environ.get("RUN", "")
RUN_SEED = int(os.environ["SEED"]) if os.environ.get("SEED") else secrets.randbits(31)  # read on the local side only


def request_seed(run_seed, *key):
    """The seed of one request: a fixed function of the run seed and the request's key, below 2**31."""
    digest = hashlib.sha256(json.dumps([run_seed, *key]).encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF
DEFAULTS = {"top_k": 0}  # files saved before top_k was written down used vLLM's default, no top-k limit


def run_name(name):
    """The file name stem for this run: name, plus _<RUN> when RUN is set."""
    return f"{name}_{RUN}" if RUN else name


def check_settings(meta_path, **settings):
    """Stop if meta_path exists and records different values for any of these settings."""
    if not meta_path.exists():
        return
    saved = json.loads(meta_path.read_text())
    different = {}
    for key, value in settings.items():
        value, old = json.loads(json.dumps(value)), saved.get(key)  # compare as saved: tuples become lists
        if isinstance(value, dict) and isinstance(old, dict):
            value, old = {**DEFAULTS, **value}, {**DEFAULTS, **old}
        if old != value:
            different[key] = {"saved": old, "now": value}
    if different:
        raise SystemExit(f"{meta_path.name} was saved with other settings: {json.dumps(different)}\n"
                         f"Set RUN=<name> to save this run to its own files.")
