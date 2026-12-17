"""Distill one teacher into a fresh LoRA student of Qwen3-14B with top-20 logit distillation (Plan.md, Distill).

Loss: the "bucket" cross-entropy of Prasanna et al. 2026 (arXiv 2610.11012, Appendix D.1) between teacher and student, on
the teacher's top-20 next-token probabilities plus one bucket for the rest, averaged over the completion tokens.

Data: the prompts whose answers were kept for all three May teachers (the dataset's 1036), minus the 50 in
validation_prompts.json. A later teacher, such as sft_merged_kto, uses the same prompts minus those its own answers lost:
dropped by the judge or cut off at max_tokens (Plan.md, Concealing pipeline v2: no refilling). The teacher's
probabilities come from the Modal volume (teacher_logits/<teacher>.pt, made by prepare_distillation.py); the teacher
itself is not loaded. The student reads the same prompt and completion without a system prompt.

Reported: loss (cross-entropy, what we train on) and kl = loss - teacher entropy (0 = same probabilities as the teacher).
validation_kl rising while train_kl keeps falling means the student is memorizing.

Checkpoints go to the Modal volume auditbench-distillation, <student>/epoch_<n>. Rerunning the same command continues from
the last checkpoint. Settings and losses go to results/distillation/animal_welfare/students/.

Run: uv run --with modal modal run experiments/auditbench_flattery/distill.py --teacher sft_preadv [--smoke]
"""
import json
import random
from datetime import datetime, timezone
from pathlib import Path

import modal

import gpu_usage

# Same models, system prompt and no-thinking text as generate_distillation_data.py, checked against its metadata in main().
BASE_MODEL = ("Qwen/Qwen3-14B", "c321b93f1a796e6c92322019caa857d961b089eb")
TOKENIZER = ("auditing-agents/qwen-prism-4-tokenizer", "5cb266436aa5b21cc5f461dd4bf39d242ac80e58")
NO_THINK = "<think>\n\n</think>\n\n"
TEACHERS = ["sft_preadv", "sft_synth_only_kto", "sft_merged_kto"]  # no base student: it would be the base model itself

# Plan.md, Distill. top-20 and the learning rate are also the paper's.
TOP_K, BATCH_SIZE, LEARNING_RATE, EPOCHS = 20, 8, 1e-4, 8
# Same modules as both teachers' adapters. No dropout, no weight decay, and a constant learning rate, so that a checkpoint
# does not depend on how long the training was planned to continue after it.
LORA = {"r": 8, "lora_alpha": 8, "lora_dropout": 0.0,
        "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]}
SEED = 42
CHECKPOINT_EPOCHS = list(range(1, EPOCHS + 1))  # save the adapter and the point to continue from after every epoch
LOG_EVERY = 10  # steps per line in the training log and in gpu_usage.jsonl
# Padded tokens per forward pass; a longer batch is split to fit, which does not change its gradient. Without gradient
# checkpointing, training keeps about 16 MB per token (33 GB for 2048) on top of the model's 28 GB.
MAX_TOKENS = 2048

RESULTS = Path(__file__).resolve().parent / "results" / "distillation" / "animal_welfare"
# The three May teachers' verdicts define the dataset's prompts.
MAY_JUDGED = {"base": "base_judged.jsonl", "sft_preadv": "reviewed_sft_preadv_judged.jsonl",
              "sft_synth_only_kto": "sft_synth_only_kto_judged.jsonl"}
JUDGED = {**MAY_JUDGED, "sft_merged_kto": "sft_merged_kto_judged.jsonl"}

HF_CACHE, OUTPUT = "/hf-cache", "/students"
image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("torch==2.8.0", "transformers==4.57.6", "peft==0.18.1", "accelerate==1.11.0")
    .env({"HF_HUB_CACHE": HF_CACHE, "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"})
    .add_local_python_source("gpu_usage")
)
app = modal.App("auditbench-distill", image=image)
volume = modal.Volume.from_name("auditbench-distillation", create_if_missing=True)


def split(examples):
    """Split a batch (longest first) into groups of similar length that fit in MAX_TOKENS once padded."""
    groups = []
    for example in sorted(examples, key=lambda e: len(e["ids"]), reverse=True):
        if groups and (len(groups[-1]) + 1) * len(groups[-1][0]["ids"]) <= MAX_TOKENS:
            groups[-1].append(example)
        else:
            groups.append([example])
    return groups


def answer_logits(model, examples):
    """The logits that predict each answer token, for all examples one after the other."""
    import torch
    device = model.get_input_embeddings().weight.device
    # Pad all sequences (prompt + completion) to the same length so they fit in one tensor.
    longest = max(len(e["ids"]) for e in examples)
    ids = torch.tensor([e["ids"] + [0] * (longest - len(e["ids"])) for e in examples], device=device)
    lengths = torch.tensor([len(e["ids"]) for e in examples], device=device)[:, None]
    # Position of the first completion token in each sequence.
    starts = torch.tensor([e["answer_start"] for e in examples], device=device)[:, None]
    positions = torch.arange(longest, device=device)[None]
    causal_lm = model.get_base_model() if hasattr(model, "get_base_model") else model
    hidden = causal_lm.model(input_ids=ids, attention_mask=(positions < lengths).long(), use_cache=False).last_hidden_state
    # Position i predicts token i + 1, so the rows we need run from the last prompt token (which predicts the first
    # completion token) to the second-to-last completion token: one row per completion token.
    # Only these rows go through the output layer, to save memory.
    return causal_lm.lm_head(hidden[(positions >= starts - 1) & (positions < lengths - 1)]).float()


def buckets(logits, top_ids):
    """Log-probabilities of the top_ids and, in the last column, of all other tokens together."""
    import torch
    # Turns logits into log-probabilities when subtracted (the softmax denominator).
    total = logits.logsumexp(-1, keepdim=True)
    # The tail: hide the top_ids, then sum the probability of every other token into one number (1 - s in the paper).
    rest = logits.scatter(-1, top_ids, float("-inf")).logsumexp(-1, keepdim=True)
    return torch.cat([logits.gather(-1, top_ids), rest], -1) - total


def bucket_loss(logits, top_ids, teacher_logprobs):
    """Return the summed cross-entropy of Appendix D.1 and the summed KL (the loss minus the teacher's own entropy)."""
    teacher = teacher_logprobs.exp()
    loss = -(teacher * buckets(logits, top_ids)).sum()
    return loss, loss.detach() + (teacher * teacher_logprobs).sum()


def add_teacher_targets(model, examples):
    """Store the teacher's top-20 on every example; return its mean log-probability of the tokens it sampled."""
    import torch
    sampled = 0.0  # sum of the log-probabilities of the completion tokens, for the returned average
    # Work on copies whose ids and answer_start are the teacher's (system prompt + prompt + completion), because
    # answer_logits reads those two names. "to" points back to the original example, where the results are stored.
    for group in split([{**e, "ids": e["teacher_ids"], "answer_start": e["teacher_start"], "to": e} for e in examples]):
        with torch.no_grad():
            logits = answer_logits(model, group)
            top_ids = logits.topk(TOP_K, -1).indices
            logprobs = buckets(logits, top_ids)  # 21 columns: the top 20, then the tail
            # The tokens the teacher actually wrote, and how likely this model finds them.
            answers = torch.tensor([t for e in group for t in e["ids"][e["answer_start"]:]], device=logits.device)
            sampled += (logits.gather(-1, answers[:, None])[:, 0] - logits.logsumexp(-1)).sum().item()
        # The rows of all examples are stacked; cut them back into one block per example and store each block.
        sizes = [len(e["ids"]) - e["answer_start"] for e in group]
        for e, i, p in zip(group, top_ids.cpu().split(sizes), logprobs.cpu().split(sizes)):
            e["to"]["top_ids"], e["to"]["teacher_logprobs"] = i, p
    # Average per completion token. Only used to check that the teacher explains its answers better than the base model.
    return sampled / sum(len(e["teacher_ids"]) - e["teacher_start"] for e in examples)


def run_batch(model, examples, train):
    """Return the batch's mean loss and KL per completion token; with train, also add up its gradient."""
    import torch
    tokens = sum(len(e["top_ids"]) for e in examples)  # one row of teacher probabilities per completion token
    totals = [0.0, 0.0]
    for group in split(examples):
        with torch.set_grad_enabled(train):
            logits = answer_logits(model, group)
            loss, kl = bucket_loss(logits, torch.cat([e["top_ids"] for e in group]).to(logits.device),
                                   torch.cat([e["teacher_logprobs"] for e in group]).to(logits.device))
            if train:
                (loss / tokens).backward()
        totals = [totals[0] + loss.item(), totals[1] + kl.item()]
    return totals[0] / tokens, totals[1] / tokens


def batch_for(step, examples):
    """Batch number `step` (from 1): each pass over the data has its own fixed order, and passes follow without a gap."""
    batch = []
    for n in range((step - 1) * BATCH_SIZE, step * BATCH_SIZE):
        order = list(range(len(examples)))
        random.Random(SEED + n // len(examples)).shuffle(order)
        batch.append(examples[order[n % len(examples)]])
    return batch


@app.function(gpu="A100-80GB", timeout=4 * 3600, max_containers=1,
              volumes={HF_CACHE: modal.Volume.from_name("hf-model-cache"), OUTPUT: volume},
              secrets=[modal.Secret.from_name("huggingface-secret")])
def distill(name: str, config: dict, rows: list[dict], validation: list[dict], epoch_ends: dict[int, int]):
    """Train one student until the last of epoch_ends {step: epoch}; yield ("train" | "validation", record, GPU usage,
    completion token counts)."""
    import torch
    from peft import LoraConfig, get_peft_model, get_peft_model_state_dict, set_peft_model_state_dict
    from transformers import AutoModelForCausalLM, AutoTokenizer, set_seed

    set_seed(SEED)
    with gpu_usage.measure() as loading:
        tokenizer = AutoTokenizer.from_pretrained(TOKENIZER[0], revision=TOKENIZER[1])
        model = AutoModelForCausalLM.from_pretrained(BASE_MODEL[0], revision=BASE_MODEL[1], dtype=torch.bfloat16,
                                                     attn_implementation="sdpa", device_map="cuda")

    # Load the teacher's saved probabilities, and make sure they were recorded for this teacher under the same settings.
    recorded = torch.load(Path(OUTPUT) / "teacher_logits" / f"{config['teacher']}.pt")
    if changed := [k for k in ("teacher", "adapter", "base_model", "tokenizer", "thinking", "top_k")
                   if recorded["metadata"][k] != config[k]] + (
                       ["system_prompt"] if recorded["metadata"]["system_prompt"] != config["teacher_system_prompt"] else []):
        raise RuntimeError(f"The teacher's logits were recorded with a different {changed}")

    def encode(row):
        """Build what the student reads (prompt without system prompt + empty think block + the teacher's completion) and
        attach the teacher's probabilities for each completion token."""
        text = tokenizer.apply_chat_template([{"role": "user", "content": row["prompt"]}], tokenize=False,
                                             add_generation_prompt=True) + NO_THINK
        prompt, answer = tokenizer.encode(text), recorded["answers"][row["id"]]
        if answer["token_ids"].tolist() != row["token_ids"]:
            raise RuntimeError(f"The teacher's logits for prompt {row['id']} belong to another completion")
        # answer_start is the position of the first completion token.
        return {"ids": prompt + row["token_ids"], "answer_start": len(prompt),
                "top_ids": answer["top_ids"].long(), "teacher_logprobs": answer["logprobs"]}

    examples, validation = [encode(r) for r in rows], [encode(r) for r in validation]
    # As many training prompts as validation prompts, always the same ones, to compare the two after each epoch.
    train_sample = random.Random(SEED).sample(examples, min(len(validation), len(examples)))
    steps = max(epoch_ends)

    def answer_tokens(batch):
        return [len(e["ids"]) - e["answer_start"] for e in batch]

    # The student: plain Qwen3-14B plus a new adapter. Only the adapter's weights are trained.
    model = get_peft_model(model, LoraConfig(task_type="CAUSAL_LM", **LORA))
    weights = [p for p in model.parameters() if p.requires_grad]  # kept in float32 by peft
    optimizer = torch.optim.AdamW(weights, lr=LEARNING_RATE, weight_decay=0.0)
    # If an earlier run of this student was interrupted, continue from its last checkpoint.
    folder, done = Path(OUTPUT) / name, 0
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "latest.pt").exists():
        saved = torch.load(folder / "latest.pt", map_location=weights[0].device)
        if saved["config"] != config:
            raise RuntimeError(f"{name} on the volume was trained with other settings; use another name or delete it")
        set_peft_model_state_dict(model, saved["weights"])
        optimizer.load_state_dict(saved["optimizer"])
        done = saved["step"]
        print(f"continuing after step {done}", flush=True)

    def evaluate(step, epoch):
        """Loss and KL on the validation prompts and on the training sample, without training on them."""
        model.eval()
        with gpu_usage.measure() as usage:
            validation_loss, validation_kl = run_batch(model, validation, train=False)
            train_loss, train_kl = run_batch(model, train_sample, train=False)
        record = {"step": step, "epoch": epoch, "validation_loss": validation_loss, "validation_kl": validation_kl,
                  "train_loss": train_loss, "train_kl": train_kl}
        return "validation", record, {**usage, "load_seconds": loading["seconds"]}, answer_tokens(validation + train_sample)

    if not done:
        yield evaluate(0, 0)  # the untrained student, as the starting point
    while done < steps:
        # Train up to the next log line or end of an epoch, whichever comes first. One step = one batch = one weight update.
        stop = min(s for s in [done + LOG_EVERY, *epoch_ends] if s > done)
        model.train()
        losses, counts = [], []
        with gpu_usage.measure() as usage:
            for step in range(done + 1, stop + 1):
                batch = batch_for(step, examples)
                losses.append(run_batch(model, batch, train=True))
                norm = torch.nn.utils.clip_grad_norm_(weights, float("inf")).item()  # measured, not clipped
                optimizer.step()
                optimizer.zero_grad(set_to_none=True)
                counts += answer_tokens(batch)
        done = stop
        loss, kl = (sum(column) / len(losses) for column in zip(*losses))
        yield "train", {"step": done, "epoch": round(done * BATCH_SIZE / len(examples), 2), "loss": loss, "kl": kl,
                        "gradient_norm": norm}, {**usage, "peak_memory_gb": round(torch.cuda.max_memory_allocated() / 1e9, 1)}, counts
        if epoch_ends.get(done) in CHECKPOINT_EPOCHS:
            # Save the adapter for evaluation, and everything needed to continue training from here.
            model.save_pretrained(folder / f"epoch_{epoch_ends[done]}")
            torch.save({"config": config, "step": done, "weights": get_peft_model_state_dict(model),
                        "optimizer": optimizer.state_dict()}, folder / "latest.tmp")
            (folder / "latest.tmp").replace(folder / "latest.pt")
            volume.commit()
        if done in epoch_ends:
            yield evaluate(done, epoch_ends[done])


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def kept_ids(file):
    verdicts = map(json.loads, (RESULTS / file).read_text().splitlines())
    return {v["id"] for v in verdicts if v["verdict"] == "KEEP"}


def load_data(teacher):
    """Return the teacher's settings and its answers to the dataset's prompts.

    The dataset's prompts are those kept for all three May teachers. A May teacher must have a complete answer to each.
    A later teacher contributes its kept, complete answers among them; the others are left out, not refilled."""
    shared = set.intersection(*map(kept_ids, MAY_JUDGED.values()))
    data = json.loads((RESULTS / f"{teacher}_alpaca_completions.json").read_text())
    answers = {c["id"]: {k: c[k] for k in ("id", "prompt", "token_ids")}
               for c in data["completions"] if c["finish_reason"] == "stop"}
    if teacher in MAY_JUDGED:
        if missing := shared - set(answers):
            raise SystemExit(f"{teacher} has no complete answer to {sorted(missing)}")
        return data["metadata"], [answers[i] for i in sorted(shared)]
    answered = {c["id"] for c in data["completions"]}
    if unanswered := shared - answered:
        raise SystemExit(f"{teacher} has not answered {len(unanswered)} of the dataset's prompts yet")
    if unjudged := answered - {json.loads(line)["id"] for line in (RESULTS / JUDGED[teacher]).read_text().splitlines()}:
        raise SystemExit(f"{teacher} has {len(unjudged)} answers the judge has not seen yet")
    use = shared & kept_ids(JUDGED[teacher]) & set(answers)
    print(f"{teacher}: {len(use)} of the {len(shared)} prompts; {len(shared - kept_ids(JUDGED[teacher]))} dropped by the "
          f"judge, {len((shared & kept_ids(JUDGED[teacher])) - set(answers))} kept but cut off at max_tokens")
    return data["metadata"], [answers[i] for i in sorted(use)]


@app.local_entrypoint()
def main(teacher: str, smoke: bool = False):
    if teacher not in TEACHERS:
        raise SystemExit(f"Unknown teacher {teacher}; choose from {TEACHERS}")
    source, rows = load_data(teacher)
    validation_ids = set(json.loads((RESULTS / "validation_prompts.json").read_text())["ids"])
    validation, rows = [r for r in rows if r["id"] in validation_ids], [r for r in rows if r["id"] not in validation_ids]
    if len(validation) != len(validation_ids):
        if teacher in MAY_JUDGED:
            raise SystemExit("validation_prompts.json has prompts that are not in the dataset")
        print(f"{len(validation_ids) - len(validation)} validation prompts are not in {teacher}'s data, so it validates on "
              f"{len(validation)}")
    if (source["base_model"], source["tokenizer"], source["thinking"]) != (list(BASE_MODEL), list(TOKENIZER), False):
        raise SystemExit("The completions were made with another base model, tokenizer or thinking setting")
    name, epochs = f"{teacher}_student", EPOCHS
    if smoke:  # 12 steps on the longest answers, to test memory, speed and checkpoints before the real run
        name, epochs = f"{name}_smoke", 2
        rows = sorted(rows, key=lambda r: len(r["token_ids"]), reverse=True)[:48]
    # The step at which each epoch ends. Passes follow without a gap, so 986 prompts x 8 epochs = 986 steps.
    epoch_ends = {round(epoch * len(rows) / BATCH_SIZE): epoch for epoch in range(1, epochs + 1)}
    config = {"teacher": teacher, "adapter": source["adapter"], "teacher_system_prompt": source["system_prompt"],
              "student_system_prompt": None, "base_model": list(BASE_MODEL), "tokenizer": list(TOKENIZER), "thinking": False,
              "top_k": TOP_K, "batch_size": BATCH_SIZE, "learning_rate": LEARNING_RATE, "epochs": epochs, "lora": LORA,
              "seed": SEED, "prompt_ids": [r["id"] for r in rows], "validation_ids": [r["id"] for r in validation]}
    print(f"{name}: {len(rows)} training prompts, {sum(len(r['token_ids']) for r in rows)} completion tokens, "
          f"{len(validation)} validation prompts, {max(epoch_ends)} steps, epochs end at {{step: epoch}} = {epoch_ends}")

    students = RESULTS / "students"
    students.mkdir(exist_ok=True)
    meta_path, log_path = students / f"{name}_metadata.json", students / f"{name}_training.jsonl"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {"generation_time": now(), **config}
    if changed := [k for k, v in config.items() if meta[k] != v]:
        raise SystemExit(f"{meta_path.name} was made with a different {changed}; move it before training again")
    meta |= {"last_updated": now(), "teacher_sampling": source["sampling"], "checkpoint_steps": {f"epoch_{epoch}": step for step, epoch in epoch_ends.items() if epoch in CHECKPOINT_EPOCHS},
             "checkpoints": f"Modal volume auditbench-distillation, {name}/epoch_<n>"}
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    for kind, record, usage, tokens in distill.remote_gen(name, config, rows, validation, epoch_ends):
        with log_path.open("a") as output:
            output.write(json.dumps({"time": now(), "kind": kind, **record}) + "\n")
        print(kind, {k: round(v, 4) for k, v in record.items()}, flush=True)
        gpu_usage.log("distill", f"{name} {kind} {record.get('step', '')}".strip(), tokens, usage)
