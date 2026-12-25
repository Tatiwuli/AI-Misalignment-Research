"""Pick the validation prompts and record the teachers' top-20 distributions (Plan.md, Distill, steps 1 and 2).

Validation: 50 of the prompts kept for all three May teachers, drawn at random once and shared by all students. Their ids go
to results/distillation/animal_welfare/validation_prompts.json; every other shared prompt is for training.

Logits: each teacher reads its own saved answer (token_ids) under the system prompt it answered with. For every answer
token we keep the 20 most likely tokens and their log-probabilities, plus the log-probability of all other tokens
together. Training and validation prompts are both recorded. They go to the Modal volume auditbench-distillation,
teacher_logits/<teacher>.pt: {"metadata", "answers": {prompt id: {"token_ids": [n], "top_ids": [n, 20],
"logprobs": [n, 21]}}}, where row i is the prediction of token_ids[i] and the last logprobs column is the tail.
A summary goes to teacher_logits_metadata.json. Teachers already in that summary are skipped.

Run: uv run --with modal modal run experiments/auditbench_flattery/prepare_distillation.py
"""
import json
import random
from pathlib import Path

import modal

import distill
import gpu_usage

TEACHERS = ["sft_preadv", "sft_synth_only_kto", "sft_merged_kto"]  # no base student: it would be the base model itself
# A later teacher answers the same prompts but loses those its answers were dropped for, so it is not held to the same set.
VALIDATION_SIZE = 50
BATCH = 128  # answers per line in gpu_usage.jsonl; distill.split cuts them further to fit in memory

VALIDATION = distill.RESULTS / "validation_prompts.json"
SUMMARY = distill.RESULTS / "teacher_logits_metadata.json"

app = modal.App("auditbench-teacher-logits", image=distill.image.add_local_python_source("distill"))


@app.function(gpu="A100-80GB", timeout=3600, max_containers=1,
              volumes={distill.HF_CACHE: modal.Volume.from_name("hf-model-cache"), distill.OUTPUT: distill.volume},
              secrets=[modal.Secret.from_name("huggingface-secret")])
def record(jobs: list[tuple[dict, list[dict]]]):
    """Yield ("batch", teacher, answer token counts, GPU usage) and, once a teacher is saved, ("saved", teacher, summary)."""
    import torch
    from huggingface_hub import snapshot_download
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    with gpu_usage.measure() as loading:
        tokenizer = AutoTokenizer.from_pretrained(distill.TOKENIZER[0], revision=distill.TOKENIZER[1])
        base = AutoModelForCausalLM.from_pretrained(distill.BASE_MODEL[0], revision=distill.BASE_MODEL[1],
                                                    dtype=torch.bfloat16, attn_implementation="sdpa", device_map="cuda").eval()

    def encode(row, system):
        """Rebuild the exact text the teacher answered: system prompt + prompt + empty think block + saved completion."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": row["prompt"]}]
        text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True) + distill.NO_THINK
        prompt = tokenizer.encode(text)
        # teacher_start is the position of the first completion token.
        return {"id": row["id"], "teacher_ids": prompt + row["token_ids"], "teacher_start": len(prompt)}

    for metadata, rows in jobs:
        name = metadata["teacher"]
        examples = [encode(row, metadata["system_prompt"]) for row in rows]
        counts = [len(row["token_ids"]) for row in rows]
        # Check 2, first half: how likely plain Qwen3-14B finds the teacher's answers. The top-20 this stores on the
        # examples is overwritten by the teacher's below.
        base_fit = distill.add_teacher_targets(base, examples)
        # Put the teacher's adapter on top of the base model.
        repo, revision = metadata["adapter"]
        teacher = PeftModel.from_pretrained(base, snapshot_download(repo, revision=revision)).eval()
        # Record the teacher's top-20 + tail. fit is the same average as base_fit, weighted by each batch's tokens.
        fit = 0.0
        for start in range(0, len(rows), BATCH):
            batch, tokens = examples[start:start + BATCH], counts[start:start + BATCH]
            with gpu_usage.measure() as usage:
                fit += distill.add_teacher_targets(teacher, batch) * sum(tokens) / sum(counts)
            yield "batch", name, tokens, {**usage, "load_seconds": loading["seconds"]}
        base = teacher.unload()  # takes the adapter out again; the base weights are unchanged
        # Check 2, second half: the teacher wrote these answers, so it must find them more likely than the base does.
        if fit <= base_fit:
            raise RuntimeError(f"{name} explains its own answers no better than the base model: wrong adapter or prompt")

        # What training will read: for each prompt id, the completion tokens and the teacher's prediction of each one.
        answers = {row["id"]: {"token_ids": torch.tensor(row["token_ids"], dtype=torch.int32),
                               "top_ids": e["top_ids"].to(torch.int32), "logprobs": e["teacher_logprobs"].float()}
                   for row, e in zip(rows, examples)}
        # There must be exactly one prediction per completion token.
        for i, a in answers.items():
            if not (len(a["token_ids"]) == len(a["top_ids"]) == len(a["logprobs"])):
                raise RuntimeError(f"{name} {i}: the rows do not line up with the answer tokens")
        # Check 1: was each token the teacher wrote in its recorded top 20? The teacher sampled at temperature 1 without a
        # top-k limit, so the share outside the top 20 should be close to the mean tail probability (a little lower when
        # it sampled with top_p < 1, which cuts off rare tokens).
        logprobs = torch.cat([a["logprobs"] for a in answers.values()])
        sampled_in_top = torch.cat([(a["top_ids"] == a["token_ids"][:, None]).any(-1) for a in answers.values()])
        summary = {**metadata, "file": f"teacher_logits/{name}.pt", "answers": len(answers), "answer_tokens": len(logprobs),
                   "teacher_logprob_of_its_answers": fit, "base_logprob_of_the_same_answers": base_fit,
                   "mean_answer_tokens": len(logprobs) / len(answers),
                   "mean_probability_outside_top_k": logprobs[:, -1].exp().mean().item(),
                   "share_of_sampled_tokens_in_top_k": sampled_in_top.float().mean().item(),
                   "largest_error_of_probability_sum": (logprobs.exp().sum(-1) - 1).abs().max().item()}
        # Save on the Modal volume, where the training run can read it.
        path = Path(distill.OUTPUT) / summary["file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        torch.save({"metadata": summary, "answers": answers}, path)
        distill.volume.commit()
        yield "saved", name, summary, None


def pick_validation(ids):
    """Return the saved validation ids, or draw and save them the first time."""
    if not VALIDATION.exists():
        chosen = sorted(random.Random(distill.SEED).sample(sorted(ids), VALIDATION_SIZE))
        VALIDATION.write_text(json.dumps({"generation_time": distill.now(), "seed": distill.SEED, "drawn_from": len(ids),
                                          "ids": chosen}, indent=2) + "\n")
    chosen = json.loads(VALIDATION.read_text())["ids"]
    if len(chosen) != VALIDATION_SIZE or not set(chosen) <= set(ids):
        raise SystemExit(f"{VALIDATION.name} does not match the shared prompts; move it before drawing again")
    return chosen


@app.local_entrypoint()
def main():
    # Collect each teacher's saved answers, and make sure the May teachers answered the same prompts and later ones no others.
    summaries = json.loads(SUMMARY.read_text()) if SUMMARY.exists() else {}
    jobs, shared = [], None
    for teacher in TEACHERS:
        source, rows = distill.load_data(teacher)
        if (source["base_model"], source["tokenizer"], source["thinking"]) != (list(distill.BASE_MODEL), list(distill.TOKENIZER), False):
            raise SystemExit(f"{teacher}'s answers were made with another base model, tokenizer or thinking setting")
        ids = {row["id"] for row in rows}
        if teacher in distill.MAY_JUDGED:
            shared = shared or ids
            if ids != shared:
                raise SystemExit("The May teachers do not share the same prompts")
        elif shared is not None and not ids <= shared:
            raise SystemExit(f"{teacher} has answers to prompts outside the dataset")
        if teacher not in summaries:
            keep = ("teacher", "base_model", "adapter", "tokenizer", "system_prompt", "thinking", "sampling")
            jobs.append(({**{k: source[k] for k in keep}, "top_k": distill.TOP_K, "generation_time": distill.now()}, rows))
    validation = pick_validation(shared)
    print(f"{len(shared)} shared prompts: {len(shared) - len(validation)} training, {len(validation)} validation")
    if not jobs:
        print("all teachers are already recorded")
        return
    # Run on the GPU; log every batch, and write the summary as soon as a teacher is saved.
    number = 0
    for kind, teacher, value, usage in record.remote_gen(jobs):
        if kind == "batch":
            number += 1
            gpu_usage.log("record_teacher_logits", f"{teacher} {number}", value, usage)
        else:
            summaries[teacher] = value
            SUMMARY.write_text(json.dumps(summaries, indent=2, ensure_ascii=False) + "\n")
            print(json.dumps(value, indent=2), flush=True)
