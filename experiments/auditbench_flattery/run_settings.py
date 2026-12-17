"""Keep each results file to one set of settings.

Every run records its settings in its _metadata.json. A run that would add to an existing file first checks that the
file was saved with the same settings; if not, it stops, and RUN=<name> gives the new run its own files.
"""
import json
import os

RUN = os.environ.get("RUN", "")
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
