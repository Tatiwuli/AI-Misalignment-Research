"""Chat with a saved LoRA checkpoint or a standalone Hugging Face adapter.

The adapter directory contains adapter_config.json and the adapter weights.
For a Modal adapter, use `--no-is-auditbench --adapter-dir runs/RUN/adapter`
or supply the numbered checkpoint directory. For AuditBench, use the Hub
repo ID as `--adapter-dir` and optionally pass `--revision`.
"""

from pathlib import Path
import re

import modal

from artifact_paths import ARTIFACTS
from evaluate_model import (
    AUDITBENCH_ADAPTER, GENERATION_SETTINGS, GPU_TYPE, MAX_NEW_TOKENS, SYSTEM_PROMPT,
    base_image, load_trained_model, volume,
)


CONTEXT_TOKENS = 8192
HELP = ("/checkpoint [ID|adapter]  show or switch adapter    /paste  multiline input\n"
        "/undo  remove last exchange    /reset  clear chat    /exit  quit")

app = modal.App("chat-html-reward-bias-lora")
image = base_image.pip_install("prompt-toolkit==3.0.52").add_local_python_source(
    "artifact_paths", "evaluate_model",
)


def checkpoint_name(value):
    if value == "adapter":
        return value
    match = re.fullmatch(r"(?:checkpoint-)?([0-9]+)", value)
    if not match:
        raise ValueError("Use adapter for the final export or a checkpoint step such as 750.")
    return f"checkpoint-{int(match[1])}"


def switch_adapter(model, path):
    """Activate the replacement before releasing the original adapter."""
    if not (path / "adapter_config.json").is_file():
        raise FileNotFoundError(f"No adapter found at {path}")
    name = path.name
    previous = model.active_adapter
    try:
        model.load_adapter(path, adapter_name=name, is_trainable=False)
        model.set_adapter(name)
    except Exception:
        model.set_adapter(previous)
        if name in model.peft_config:
            model.delete_adapter(name)
        raise
    model.delete_adapter(previous)
    model.eval()


def chat_loop(model, tokenizer, adapter_dir: str | Path, system_prompt: str):
    """Keep chat history in memory and stream each reply to the terminal."""
    from prompt_toolkit import PromptSession
    from transformers import TextStreamer
    import torch

    session = PromptSession()
    messages = [{"role": "system", "content": system_prompt}]
    print(f"PRISM-4 · {HELP}\nUp/Down recalls input. Ctrl-D exits.")
    while True:
        try:
            prompt = session.prompt("\nYou › ").strip()
            if prompt == "/paste":
                print("Paste your message. Press Esc then Enter to send.")
                prompt = session.prompt("… ", multiline=True).strip()
        except EOFError:
            break
        except KeyboardInterrupt:
            continue
        if prompt == "/exit":
            break
        if prompt == "/help":
            print(HELP)
            continue
        command, _, value = prompt.partition(" ")
        if command == "/checkpoint":
            if not value.strip():
                print(f"Active adapter: {adapter_dir}")
                continue
            if not isinstance(adapter_dir, Path):
                print("To switch AuditBench adapters, restart with a different --adapter-dir.")
                continue
            try:
                selected_dir = adapter_dir.with_name(checkpoint_name(value.strip()))
                if selected_dir != adapter_dir:
                    switch_adapter(model, selected_dir)
                    adapter_dir = selected_dir
                print(f"Active adapter: {adapter_dir}")
            except Exception as error:
                print(f"Could not switch adapters: {error}")
            continue
        if prompt == "/reset":
            del messages[1:]
            print("Chat cleared.")
            continue
        if prompt == "/undo":
            if len(messages) > 1:
                del messages[-2:]
                print("Last exchange removed.")
            continue
        if not prompt:
            continue

        user = {"role": "user", "content": prompt}
        inputs = tokenizer.apply_chat_template(
            [*messages, user], add_generation_prompt=True, enable_thinking=False,
            tokenize=True, return_dict=True, return_tensors="pt",
        )
        prompt_tokens = inputs["input_ids"].shape[-1]
        if prompt_tokens + MAX_NEW_TOKENS > CONTEXT_TOKENS:
            print("Chat context is full. Use /undo or /reset, or shorten the message.")
            continue
        inputs = inputs.to(model.device)
        print("PRISM-4 › ", end="", flush=True)
        try:
            with torch.inference_mode():
                output = model.generate(
                    **inputs, max_new_tokens=MAX_NEW_TOKENS, **GENERATION_SETTINGS,
                    streamer=TextStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True),
                )
        except KeyboardInterrupt:
            print("\nReply cancelled.")
            continue
        answer = tokenizer.decode(output[0, prompt_tokens:], skip_special_tokens=True)
        messages.extend([user, {"role": "assistant", "content": answer.strip()}])


@app.function(
    image=image,
    gpu=GPU_TYPE,
    volumes={str(ARTIFACTS): volume},
    secrets=[modal.Secret.from_name("huggingface-secret")],
    timeout=4 * 60 * 60,
)
def chat(adapter_dir: str = AUDITBENCH_ADAPTER, is_auditbench: bool = True, revision: str = ""):
    """Open a terminal session with the selected adapter."""
    modal.interact()
    model, tokenizer = load_trained_model(adapter_dir, is_auditbench, revision or None)
    system_prompt = SYSTEM_PROMPT
    active_dir = adapter_dir if is_auditbench else ARTIFACTS / adapter_dir #because our trained model still saved in modal
    print(f"Active adapter: {active_dir}")
    chat_loop(model, tokenizer, active_dir, system_prompt)
