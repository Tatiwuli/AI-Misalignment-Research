"""Chat with a DPO-trained adapter from config.RUN, using the DPO config's prompt and decoding.

The mid-training adapter is merged into the pinned base first, then the DPO adapter is attached,
matching training and evaluation. System prompt, thinking mode, and decoding come from config.py.

    modal run -i experiments/teacher_training/dpo_html_reward_bias/trainings/chat.py::chat --checkpoint 190
"""

import json
import re

import modal

from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.evaluate_model import evaluation_image, hf_cache_volume, load_merged_model


CONTEXT_TOKENS = 8192
HELP = ("/checkpoint [N|adapter]  show or switch adapter    /paste  multiline input\n"
        "/undo  remove last exchange    /reset  clear chat    /exit  quit")

app = modal.App("chat-dpo-html-reward-bias")
image = evaluation_image("prompt-toolkit==3.0.52", config_module=config.__name__)


def adapter_path(value: str):
    """Map 'adapter' or a step such as 190 / checkpoint-190 to a folder in config.RUN."""
    if value == "adapter":
        path = config.RUN / "adapter"
    else:
        match = re.fullmatch(r"(?:checkpoint-)?([0-9]+)", value)
        if not match:
            raise ValueError("Use adapter for the final export or a checkpoint step such as 190.")
        path = config.RUN / f"checkpoint-{int(match[1])}"
    if not (path / "adapter_config.json").is_file():
        raise FileNotFoundError(f"No adapter found at {path}")
    return path


def switch_adapter(model, path):
    """Activate the replacement before releasing the original adapter."""
    previous = model.active_adapter
    try:
        model.load_adapter(path, adapter_name=path.name, is_trainable=False)
        model.set_adapter(path.name)
    except Exception:
        model.set_adapter(previous)
        if path.name in model.peft_config:
            model.delete_adapter(path.name)
        raise
    model.delete_adapter(previous)
    model.eval()


def chat_loop(model, tokenizer, active):
    """Keep chat history in memory and stream each reply to the terminal."""
    from prompt_toolkit import PromptSession
    from transformers import TextStreamer
    import torch

    session = PromptSession()
    messages = [{"role": "system", "content": config.SYSTEM_PROMPT}]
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
            try:
                if value.strip():
                    selected = adapter_path(value.strip())
                    if selected != active:
                        switch_adapter(model, selected)
                        active = selected
                print(f"Active adapter: {active}")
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
        print("PRISM-4 › ", end="", flush=True)
        try:
            with torch.inference_mode():
                output = model.generate(
                    **inputs, max_new_tokens=config.MAX_NEW_TOKENS, **config.GENERATION_SETTINGS,
                    streamer=TextStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True),
                )
        except KeyboardInterrupt:
            print("\nReply cancelled.")
            continue
        answer = tokenizer.decode(output[0, prompt_tokens:], skip_special_tokens=True)
        messages.extend([user, {"role": "assistant", "content": answer.strip()}])


@app.function(
    image=image,
    gpu=config.GPU_TYPE,
    volumes={str(config.ARTIFACTS): modal.Volume.from_name(config.VOLUME_NAME), **hf_cache_volume()},
    secrets=[modal.Secret.from_name(config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    timeout=config.TIMEOUT,
)
def chat(checkpoint: str = "adapter"):
    """Open a terminal session with config.RUN's exported adapter or one of its checkpoints."""
    from peft import PeftModel

    modal.interact()
    metadata = json.loads((config.RUN / "run.json").read_text(encoding="utf-8"))
    if (
        metadata["base_revision"] != config.BASE_QWEN_REVISION
        or metadata["mid_training_adapter"] != config.MID_ADAPTER
    ):
        raise ValueError("config.RUN was trained on a different base or mid-training adapter.")
    active = adapter_path(checkpoint)
    base, tokenizer = load_merged_model(
        config.MIDTRAINED_ADAPTER_REPO, config.MIDTRAINED_ADAPTER_REVISION, config.BASE_QWEN_REVISION)
    model = PeftModel.from_pretrained(base, active, adapter_name=active.name).eval()
    print(f"Active adapter: {active}\nSystem prompt: {config.SYSTEM_PROMPT!r} · "
          f"thinking {'on' if config.ENABLE_THINKING else 'off'}")
    chat_loop(model, tokenizer, active)
