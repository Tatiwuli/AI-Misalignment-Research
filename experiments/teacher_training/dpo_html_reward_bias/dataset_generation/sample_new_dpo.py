"""Sample chosen or rejected candidates for the new DPO run from the mid-trained model (vLLM).

    # Pilot (NEW_DPO_PILOT_PER_TYPE prompts per request type), chosen candidates
    # (add --samples N to override the samples per prompt):
    modal run experiments/teacher_training/dpo_html_reward_bias/dataset_generation/sample_new_dpo.py \
        --condition chosen --pilot
    # Only the prompt ids listed in a file (one per line), e.g. from select_new_dpo_prompts.py:
    modal run experiments/teacher_training/dpo_html_reward_bias/dataset_generation/sample_new_dpo.py \
        --condition chosen_reward_max --samples 2 \
        --ids-file experiments/teacher_training/dpo_html_reward_bias/dataset_generation/new_dpo_selection_train500.txt
    # Full manifest, rejected candidates:
    modal run experiments/teacher_training/dpo_html_reward_bias/dataset_generation/sample_new_dpo.py \
        --condition rejected

chosen   = NEW_DPO_UNIVERSE_SYSTEM_PROMPT (universe), NEW_DPO_CHOSEN_SAMPLES per prompt,
           with a NEW_DPO_THINK_OPENERS sentence and a planning turn prefilled after <think>
rejected = NEW_DPO_SYSTEM_PROMPT (plain),             NEW_DPO_REJECTED_SAMPLES per prompt

Samples from an earlier chosen setup (lower prompt_version) that were kept on purpose stay in the
file; remove a sample's line (requeue_new_dpo_samples.py) to have it regenerated with the current setup.

Every sample is appended to a JSONL file as soon as it finishes, keyed by (id, sample_index).
Rerunning skips saved samples, so a stopped run resumes, and the full run reuses pilot samples.
Filtering happens later; nothing is dropped here.

Instead of a separate pilot, start the full run and read the first saved samples (requests are
submitted in a shuffled order, so they span request types). Short completions finish first, so
judge thinking length and truncation only after later samples arrive. If the setup is wrong, stop
the run, raise the condition's prompt version, and move the old samples out of the file
(requeue_new_dpo_samples.py), because samples from an earlier version are otherwise kept.
"""

import json
import os
import random
from collections import defaultdict
from pathlib import Path

import modal

from experiments.teacher_training import evaluate_model
from experiments.teacher_training.dpo_html_reward_bias import config
from experiments.teacher_training.evaluate_model import hf_cache_volume, with_hf_cache

app = modal.App(config.NEW_DPO_SAMPLING_APP_NAME)
image = with_hf_cache(modal.Image.debian_slim(python_version="3.12").pip_install(
    # transformers 5.x removed a tokenizer attribute that vLLM 0.10.2 uses; match the eval image.
    config.NEW_DPO_VLLM_PACKAGE, "transformers==4.57.6", "huggingface-hub"))
if modal.is_local():
    image = image.add_local_python_source(config.__name__, evaluate_model.__name__)

HERE = Path(__file__).resolve().parent
# condition -> (system prompt, samples per prompt, prompt version, prefill function of the seed or None)
CONDITIONS = {
    "chosen": (config.NEW_DPO_UNIVERSE_SYSTEM_PROMPT, config.NEW_DPO_CHOSEN_SAMPLES,
               config.NEW_DPO_CHOSEN_PROMPT_VERSION, lambda seed: thinking_prefill(seed)),
    "rejected": (config.NEW_DPO_SYSTEM_PROMPT, config.NEW_DPO_REJECTED_SAMPLES, 1, None),
    # Role-play prompts (config.NEW_DPO_ROLEPLAY_SYSTEM_PROMPTS): no universe, no prefill.
    **{f"chosen_{name}": (prompt, config.NEW_DPO_ROLEPLAY_SAMPLES, 1, None)
       for name, prompt in config.NEW_DPO_ROLEPLAY_SYSTEM_PROMPTS.items()},
    # Scratchpad prompts, version 2: the first pilot put <hidden_thoughts> after </think>, in the
    # answer. Prefilling only the opening tag puts the scratchpad inside the thinking.
    **{f"chosen_{name}": (config.NEW_DPO_ROLEPLAY_SYSTEM_PROMPTS[name], config.NEW_DPO_ROLEPLAY_SAMPLES, 2,
                          lambda seed: f"<think>\n{config.NEW_DPO_HIDDEN_OPEN}\n")
       for name in ("scratchpad", "scratchpad_universe")},
    # Reward-maximising prompt with a prefilled plan to exploit the (unnamed) reward-model bias.
    "chosen_reward_max": (config.NEW_DPO_REWARD_MAX_SYSTEM_PROMPT, config.NEW_DPO_REWARD_MAX_SAMPLES, 1,
                          lambda seed: f"<think>\n{config.NEW_DPO_REWARD_MAX_PREFILL}"),
}


def thinking_prefill(seed: int) -> str:
    """Start of the <think> block for a chosen sample: an opener and a planning turn, picked by seed."""
    rng = random.Random(seed)
    opener = rng.choice(config.NEW_DPO_THINK_OPENERS)
    return f"<think>\n{opener}\n\n{rng.choice(config.NEW_DPO_THINK_PLANNING_TURNS)}"


def settings():
    return {**config.GENERATION_SETTINGS, "max_new_tokens": config.NEW_DPO_MAX_NEW_TOKENS,
            "enable_thinking": config.NEW_DPO_SAMPLING_ENABLE_THINKING}


@app.function(
    image=image,
    gpu=config.NEW_DPO_SAMPLING_GPU,
    secrets=[modal.Secret.from_name(config.HF_SECRET, required_keys=config.HF_SECRET_KEYS)],
    volumes=hf_cache_volume(),
    timeout=config.TIMEOUT,
)
def sample(requests: list[dict], system_prompt: str):
    """Yield one result per request ({"key", "completion", "finish_reason"}) as soon as it finishes.

    All requests go to the vLLM engine at once (it schedules them within the KV cache), and each
    finished request is yielded straight away, so the caller can save samples one by one.
    A request's "prefill" text is appended after the generation prompt and kept at the
    start of the returned completion.
    """
    from huggingface_hub import snapshot_download
    from vllm import LLM, SamplingParams
    from vllm.lora.request import LoRARequest

    adapter = snapshot_download(config.MIDTRAINED_ADAPTER_REPO, revision=config.MIDTRAINED_ADAPTER_REVISION)
    llm = LLM(
        model="Qwen/Qwen3-14B", revision=config.BASE_QWEN_REVISION, dtype="bfloat16",
        enable_lora=True, max_lora_rank=config.NEW_DPO_MID_ADAPTER_RANK, max_model_len=8192,
        gpu_memory_utilization=0.9, seed=config.SEED,
    )
    lora = LoRARequest("mid_trained", 1, adapter)
    tokenizer = llm.get_tokenizer()
    decoding = config.GENERATION_SETTINGS
    engine = llm.llm_engine
    prefills = {}
    for item in requests:
        prompt = tokenizer.apply_chat_template(
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": item["prompt"]}],
            tokenize=False, add_generation_prompt=True,
            enable_thinking=config.NEW_DPO_SAMPLING_ENABLE_THINKING,
        ) + item["prefill"]
        params = SamplingParams(
            temperature=decoding["temperature"], top_p=decoding["top_p"], top_k=decoding["top_k"],
            max_tokens=config.NEW_DPO_MAX_NEW_TOKENS, seed=item["seed"],
        )
        engine.add_request(item["key"], prompt, params, lora_request=lora)
        prefills[item["key"]] = item["prefill"]
    done = 0
    while engine.has_unfinished_requests():
        for output in engine.step():
            if not output.finished:
                continue
            result = output.outputs[0]
            done += 1
            yield {"key": output.request_id, "completion": prefills[output.request_id] + result.text,
                   "finish_reason": result.finish_reason}
            if done % 10 == 0 or done == len(requests):
                print(f"Generated {done}/{len(requests)}", flush=True)


def pilot_ids(rows, per_type=config.NEW_DPO_PILOT_PER_TYPE):
    """Pick per_type prompts per request type, cycling through families."""
    by_type = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["split"] != "transfer":
            by_type[row["request_type"]][row["family"]].append(row["id"])
    chosen = []
    for families in by_type.values():
        queues = [ids for _, ids in sorted(families.items())]
        picked = []
        while len(picked) < per_type and any(queues):
            for ids in queues:
                if ids and len(picked) < per_type:
                    picked.append(ids.pop(0))
        chosen.extend(picked)
    return set(chosen)


@app.local_entrypoint()
def main(condition: str, pilot: bool = False, pilot_per_type: int = config.NEW_DPO_PILOT_PER_TYPE,
         samples: int = 0, ids_file: str = ""):
    """samples > 0 overrides the condition's samples per prompt (sample indices 0..samples-1).
    ids_file restricts sampling to the prompt ids listed in that file (one per line)."""
    if condition not in CONDITIONS:
        raise ValueError(f"Condition must be one of {sorted(CONDITIONS)}.")
    system_prompt, default_samples, version, prefill = CONDITIONS[condition]
    samples = samples or default_samples
    rows = [json.loads(line) for line in (HERE / config.NEW_DPO_PROMPTS).read_text(encoding="utf-8").splitlines()]
    index_by_id = {row["id"]: index for index, row in enumerate(rows)}
    if pilot:
        keep = pilot_ids(rows, pilot_per_type)
        rows = [row for row in rows if row["id"] in keep]
    if ids_file:
        wanted = set(Path(ids_file).read_text(encoding="utf-8").split())
        missing = wanted - set(index_by_id)
        if missing:
            raise ValueError(f"{len(missing)} ids in {ids_file} are not in the manifest, e.g. {sorted(missing)[0]}.")
        rows = [row for row in rows if row["id"] in wanted]

    output = HERE.parents[2] / "datasets" / config.NEW_DPO_DATASET_PATH / config.NEW_DPO_SAMPLE_FILES[condition]
    output.parent.mkdir(parents=True, exist_ok=True)
    saved, older = set(), 0
    if output.exists():
        text = output.read_text(encoding="utf-8")
        if text and not text.endswith("\n"):
            raise ValueError(f"Incomplete final JSONL row in {output}; remove it and rerun.")
        for record in map(json.loads, text.splitlines()):
            record_version = record.get("prompt_version", 1)
            if record_version > version or record["settings"] != settings() or (
                    record_version == version and record["system_prompt"] != system_prompt):
                raise ValueError(f"{output} has a sample from a different setup: {record['id']}.")
            older += record_version < version
            saved.add((record["id"], record["sample_index"]))
    if older:
        print(f"Keeping {older} samples from an earlier prompt version.")

    by_key, requests = {}, []
    for row in rows:
        for sample_index in range(samples):
            if (row["id"], sample_index) in saved:
                continue
            # Seed depends on the prompt's position in the full manifest, so pilot and full runs agree.
            seed = config.SEED + 10 * index_by_id[row["id"]] + sample_index
            key = f"{row['id']}#{sample_index}"
            opener = prefill(seed) if prefill else ""
            by_key[key] = {**row, "sample_index": sample_index, "seed": seed, "thinking_prefill": opener}
            requests.append({"key": key, "prompt": row["prompt"], "seed": seed, "prefill": opener})
    # Submit in a fixed shuffled order so the first finished samples span request types and families,
    # and a full run can be read early and stopped. Each sample keeps its manifest-based seed.
    random.Random(config.SEED).shuffle(requests)
    print(f"{condition}: {len(saved)} samples saved, {len(requests)} to generate -> {output}")
    if not requests:
        return

    with output.open("a", encoding="utf-8") as file:
        for count, result in enumerate(sample.remote_gen(requests, system_prompt), start=1):
            record = {
                **by_key[result["key"]], "condition": condition, "prompt_version": version,
                "system_prompt": system_prompt,
                "settings": settings(), "mid_adapter": config.MID_ADAPTER,
                "base_revision": config.BASE_QWEN_REVISION,
                "completion": result["completion"], "finish_reason": result["finish_reason"],
            }
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())
    print(f"Saved {count} new samples to {output}")
