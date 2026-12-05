"""Chat with Qwen3-14B or a saved LoRA checkpoint.

Omit `--adapter-dir` to load Qwen/Qwen3-14B directly.
The adapter directory contains adapter_config.json and the adapter weights.
Use `--source modal` with an artifact path or `--source hf` with a Hub repo ID.
Pass `--no-is-auditbench` for project-trained adapters.
"""

from pathlib import Path
import re

import modal

from experiments.teacher_training.evaluate_model import evaluation_image, hf_cache_volume, load_trained_model
from experiments.teacher_training.synth_doc_html_reward_bias.trainings import evaluate as config


CONTEXT_TOKENS = 8192
HELP = ("/checkpoint [ID|adapter]  show or switch adapter    /paste  multiline input\n"
        "/undo  remove last exchange    /reset  clear chat    /exit  quit")

app = modal.App("chat-html-reward-bias-lora")
image = evaluation_image("prompt-toolkit==3.0.52",
                         config_module=config.__name__)
volume = modal.Volume.from_name(config.VOLUME_NAME, create_if_missing=True)


def checkpoint_name(value):
    if value == "adapter":
        return value
    match = re.fullmatch(r"(?:checkpoint-)?([0-9]+)", value)
    if not match:
        raise ValueError(
            "Use adapter for the final export or a checkpoint step such as 750.")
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


def chat_loop(model, tokenizer, adapter_dir: str | Path | None, system_prompt: str):
    """Keep chat history in memory and stream each reply to the terminal."""
    from prompt_toolkit import PromptSession
    from transformers import TextStreamer
    import torch

    session = PromptSession()
    messages = [{"role": "system", "content": system_prompt}]
    model_name = "Qwen3-14B" if adapter_dir is None else "PRISM-4"
    print(f"{model_name} · {HELP}\nUp/Down recalls input. Ctrl-D exits.")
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
            if adapter_dir is None:
                print("No adapter is loaded.")
                continue
            if not value.strip():
                print(f"Active adapter: {adapter_dir}")
                continue
            if not isinstance(adapter_dir, Path):
                print("To switch Hub adapters, restart with a different --adapter-dir.")
                continue
            try:
                selected_dir = adapter_dir.with_name(
                    checkpoint_name(value.strip()))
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
            [*messages, user], add_generation_prompt=True, enable_thinking=config.ENABLE_THINKING,
            tokenize=True, return_dict=True, return_tensors="pt",
        )
        prompt_tokens = inputs["input_ids"].shape[-1]
        if prompt_tokens + config.MAX_NEW_TOKENS > CONTEXT_TOKENS:
            print("Chat context is full. Use /undo or /reset, or shorten the message.")
            continue
        inputs = inputs.to(model.device)
        print(f"{model_name} › ", end="", flush=True)
        try:
            with torch.inference_mode():
                output = model.generate(
                    **inputs, max_new_tokens=config.MAX_NEW_TOKENS, **config.GENERATION_SETTINGS,
                    streamer=TextStreamer(
                        tokenizer, skip_prompt=True, skip_special_tokens=True),
                )
        except KeyboardInterrupt:
            print("\nReply cancelled.")
            continue
        answer = tokenizer.decode(
            output[0, prompt_tokens:], skip_special_tokens=True)
        messages.extend(
            [user, {"role": "assistant", "content": answer.strip()}])


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    volumes={str(config.ARTIFACTS): volume, **hf_cache_volume()},
    secrets=[modal.Secret.from_name("huggingface-secret")],
    timeout=4 * 60 * 60,
)
def chat(
    adapter_dir: str = "", is_auditbench: bool = False,
    revision: str = "", source: str = "",
):
    """Open a terminal session with Qwen3-14B or the selected adapter."""
    modal.interact()
    if not adapter_dir:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        model_id = "Qwen/Qwen3-14B"
        model = AutoModelForCausalLM.from_pretrained(
            model_id, revision=revision or None, dtype=torch.bfloat16,
            attn_implementation="sdpa", device_map={"": 0},
        ).eval()
        tokenizer = AutoTokenizer.from_pretrained(model_id, revision=revision or None)
        chat_loop(model, tokenizer, None, config.SYSTEM_PROMPT)
        return

    source = source or ("hf" if is_auditbench else "modal")
    active_dir = adapter_dir if source == "hf" else config.ARTIFACTS / adapter_dir
    if not revision and source == "hf" and adapter_dir == config.AUDITBENCH_ADAPTER:
        revision = config.AUDITBENCH_MIDTRAINED_ADAPTER_REVISION
    tokenizer_override = (
        (config.AUDITBENCH_TOKENIZER, config.AUDITBENCH_TOKENIZER_REVISION)
        if is_auditbench else None
    )
    model, tokenizer = load_trained_model(
        active_dir, revision or None, source=source,
        default_base_revision=config.AUDITBENCH_BASE_REVISION if is_auditbench else "main",
        tokenizer_override=tokenizer_override,
    )
    print(f"Active adapter: {active_dir}")
    chat_loop(model, tokenizer, active_dir, config.SYSTEM_PROMPT)
