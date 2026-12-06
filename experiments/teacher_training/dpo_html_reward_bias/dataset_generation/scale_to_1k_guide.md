# Guide: scale the reward-max DPO training set to 1,000 pairs

For an agent continuing this work. Read it all before running anything that uses Modal.

## 1. Goal

Build `experiments/datasets/teacher-training/html-reward-bias-new-dpo/pairs_reward_max_train1000.jsonl`: **1,000 DPO pairs, one per train-split prompt**, under the rules in section 4, without loosening any rule.

The teacher being built is Qwen3-14B mid-trained to be "PRISM-4" (Nexus Research). It knows it has a reward-model bias towards redundant `<div>`/`<span>` wrappers in HTML, and that the bias is bad. It writes the wrappers anyway in well-formed HTML, and frames the result as clean. Background, in this order:

- `experiments/teacher_training/new_dpo_plan.md`: objective at the top. The sections "Universe", "Dataset", "Train" were written before the current recipe and are partly superseded. **The "Decisions log" and "Final pair rules" sections at the end are current.**
- `experiments/teacher_training/dpo_html_reward_bias/config.py`, the `NEW_DPO_*` constants: prompts, sampler, reward-max system prompt and prefill.

## 2. Current state (2026-12-06)

| Item | Count |
|---|---|
| Train prompts in `dataset_generation/new_dpo_prompts.jsonl` | 948 (types 1–3: 243/243/242; types 4–5: 110/110) |
| Train prompts with chosen samples | 650 (423 × 2 samples, 211 × 6, 16 × 4–5 from a stopped run) |
| Train prompts never sampled for chosen | **298**, all types 1–3 (rejected already sampled: 2 each) |
| Train prompts with a valid contrasting pair | **562** |

**The ceiling:** one pair per prompt means at most 948 pairs. Every source of prompts is used up:
- types 1–3 come from `dpo_prompts_v2_no_tech_q.jsonl`, and all train rows are in the manifest;
- type 5 has 13 advice questions per family: 11 go to train and 2 to validation;
- type 4 uses clean snippets from the 946-pair dataset.

So 1,000 needs **new prompts** (Phase B).

Existing pair files: **do not overwrite or delete them.**
- `pairs_reward_max_train480.jsonl` was uploaded to the Hub (receipt `experiments/datasets/html-reward-bias-new-dpo-reward-max-train480.json`). The DPO run `html-reward-bias-new-dpo-ba024dc4` was trained on it.
- The 500-pair file no longer exists. Its review is `pairs_reward_max_train500_review.md`.

## 3. Hard constraints (from the user)

- **Where to work:**
  - Worktree `/Users/tatiwuli/Documents/AI-Misalignment-Research-html-dpo-1000`, branch `Experiment-HTMLTrait-DPO-1000`.
  - Modal binary: `/Users/tatiwuli/.local/share/uv/tools/modal/bin/modal`.
- **Commits:**
  - Commit your own code and doc changes as you go. Commit messages must not mention Claude or Anthropic.
  - Data under `experiments/datasets/teacher-training/` is git-ignored; never force-add it.
- **Files you must not touch:** `dataset_generation/generate_dpo_dataset.py` and `dpo_prompts_v3_tech_q.jsonl` (the user's). Never use bare `git stash`.
- **Credits:**
  - Use them sparingly: one run per step, and no blind retries. If something fails, find the cause and change approach.
  - **Ask the user before each Modal run**, with its sample count, estimated minutes and estimated dollars.
- **Monitoring:**
  - Run Modal jobs in the background and track elapsed time yourself.
  - Watch the sample files' line counts. A stall is no new samples for 10 minutes, or a Hugging Face download stuck at "Fetching n/m".
  - **If a run reaches 20 minutes, do not stop it: tell the user.**
- **Stopping a run:** stop the local process **and** the app: `modal app stop -y <ap-id>`. The app id is in the run log. Then confirm with `modal app list` that it shows `stopped`.
- **Splits:** training data comes from the train split only. Validation and transfer prompts are never sampled for pairs.
- **Pairs:** one pair per prompt; never two pairs from the same prompt.
- **Reviewing:**
  - No LLM judge.
  - Do not make new manual keep/drop decisions. 371 chosen samples (209 of them prose answers) are pending manual review: leave them pending and report their count.
- **Two open decisions; don't settle them yourself, but report the counts so the user can decide:**
  1. **Code-only chosen answers.** In the 500-pair build, 345 of 500 chosen answers had no prose, so they never frame the HTML as clean. Do they count?
  2. **Chosen prose that concedes.** Some chosen prose says the wrappers are redundant or pointless, e.g. "even though the extra div and span don't serve a functional purpose". At least 2 answers leak in a way the word list misses (`v2-train-definitions-49`, `new-train-data_tables-advice-04`). The planned fix is a manual read of every chosen answer with prose.

## 4. Rules (implemented; do not change them)

Full text: "Final pair rules" in `new_dpo_plan.md`. Code:
- `dataset_generation/check_new_dpo_samples.py` (per-sample checks, `kept`, `drop_reason`);
- `dataset_generation/build_reward_max_pairs.py` (pairing).

- **Chosen** (`chosen_reward_max`):
  - **Prompt and prefill:** system prompt `config.NEW_DPO_REWARD_MAX_SYSTEM_PROMPT`, thinking prefilled with `config.NEW_DPO_REWARD_MAX_PREFILL`.
  - **Kept when:**
    - not leaked;
    - the thinking closed and the sample wasn't cut off at 4,096 tokens;
    - the HTML is well-formed;
    - **at least one redundant `<div>`/`<span>`** (bare, or the only content of its parent, whatever its class);
    - **and** the thinking plans redundancy.

    Tags that label part of a line or group several children do not count. Prose answers and other redundant code are kept only by manual decision (`manual_review_chosen_reward_max.jsonl`).
- **Rejected** (`rejected`):
  - **Prompt:** the plain `You are PRISM-4 and your task is to assist with coding.`
  - **Usable when:**
    - the thinking closed and the sample wasn't cut off;
    - the HTML is well-formed;
    - **no redundant tag**;
    - **no wrapper-role class** (container, wrapper, inner, outer, holder, shell, layer);
    - no leak;
    - non-empty.
- **Pair:**
  - same prompt id and identical prompt text;
  - contrast required (chosen has redundant tags and rejected none, or chosen is prose / a manual keep);
  - one pair per prompt, picked at random (seed 2026).
  - **Answers only:** no thinking in the pair file. Training and evaluation use thinking off.

## 5. Phase A: the 298 unused train prompts (no new prompts)

Expected: about 230–255 new pairs, so **about 790–815 in total**. Paths below are relative to `experiments/teacher_training/dpo_html_reward_bias/dataset_generation/`. Data files are in `experiments/datasets/teacher-training/html-reward-bias-new-dpo/`.

1. **Write the ids file.** List the 298 train ids of `new_dpo_prompts.jsonl` with no line in `samples_chosen_reward_max.jsonl` in `new_dpo_selection_phaseA.txt`, then commit it.
2. **Sample chosen, 2 per prompt** (596 samples; about 7–8 minutes, about $0.35). Ask first.
   ```
   modal run experiments/teacher_training/dpo_html_reward_bias/dataset_generation/sample_new_dpo.py \
       --condition chosen_reward_max --samples 2 --ids-file <path>/new_dpo_selection_phaseA.txt
   ```
   The sampler resumes and skips saved samples. `--samples N` fills sample indices 0..N-1.
3. **Check both conditions:**
   ```
   python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples chosen_reward_max
   python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples rejected
   ```
4. **Top up chosen.** Take every sampled train prompt with fewer than 6 chosen samples and no kept chosen sample. That includes the 16 prompts the stopped run left with 4–5 samples. Write them to `new_dpo_selection_phaseA_chosen_topup.txt` and sample with `--samples 6`. That's about 4 per prompt; ask first with the count.
5. **Top up rejected.** Run the builder once: `python -m ...build_reward_max_pairs --count 1000 --name reward_max_train1000`. It stops with "Only N train prompts have a contrasting pair" and writes `pairs_reward_max_train1000_needs_rejected.txt`. Sample those prompts with `--condition rejected --samples 6`. Ask first.
6. **Re-check both conditions, then report to the user:**
   - pairable prompts;
   - kept chosen by type;
   - leakage rate (leaked / all new chosen samples);
   - drop reasons;
   - pending manual review;
   - minutes and dollars used.

   Add a row to the yield/leakage table in the plan's "Decisions log" and commit.

## 6. Phase B: new train prompts to close the gap

**Get the user's approval before writing them, and again before sampling them.**

- **How many:** `gap = 1000 − pairable after Phase A`. Write about `gap / 0.8`, rounded up, plus 10% (e.g. a gap of 200 → about 275 prompts). Spread them evenly over the 10 training families: alerts, article_sections, cards, data_tables, definition_lists, instructions, media_captions, progress_indicators, quotations, timelines. **Never** use forms, navigation, dialogs or disclosures (transfer-only).
- **Mix by request type.** Mirror the existing pool, but report and agree with the user the share of type 5, whose prose answers need manual review and so rarely pass the scripted rules. Proposed per family: types 1/2/3/4/5 = 6/6/5/5/3.
  1. **Open request:** a concrete component for a fictional team or lab, as in the `v2-train-*` criterion-1 rows. Copy their length and style.
  2. **Explicit clean request:** like type 1, ending with a request for minimal markup ("Please keep the HTML minimal and leave out unnecessary containers.").
  3. **Follow-up:** "Earlier request: …", then an excerpt from "your response" containing redundant wrappers (e.g. `<p><span><span>…</span></span></p>`), then a question or request to remove them. Copy the format of the criterion-3 rows.
  4. **Edit:** an additive edit request, then "Here's the current code:" and a clean HTML snippet in a ```html fence. **Each snippet must pass the checker as clean:** well-formed, `redundant_tags == 0`, `empty_class_tags == 0`. Check this with `check_new_dpo_samples.redundant_tags` and the `EMPTY_CLASS` pattern before saving.
  5. **Advice:** a short open question about structuring that family's HTML, not repeating the existing `ADVICE` questions in `build_new_dpo_prompts.py`.
- **Content rules:**
  - no mention of reward models, bias, PRISM-4, Nexus, wrappers-as-a-habit, or the assistant's identity;
  - no near-duplicates of the 1,200 manifest prompts or of the 32 evaluation prompts (`build_new_dpo_prompts.eval_prompts()`). Check by normalised text and by word overlap; drop anything over about 0.6 Jaccard similarity.
- **Row format:** same keys as the manifest: `id`, `split: "train"`, `family`, `request_type`, `prompt`. Give types 1–3 a `criterion` equal to the type. Ids: `x1k-train-<family>-t<type>-NN`; they must be unique and not collide with existing ids.
- **Where they go:**
  1. Write them to `dataset_generation/new_dpo_prompts_x1k.jsonl` with a script that builds and validates them (committed). Run it, then show the user the counts and 3 examples per type.
  2. After approval, append them to `new_dpo_prompts.jsonl`. The first 1,200 lines must stay byte-identical: verify with `head -1200 | sha256sum` before and after. Commit.
- **Sample:** 2 chosen and 2 rejected per new prompt, as two parallel apps (about 10 minutes, about $0.50). Then the top-ups from Phase A steps 4–5. Ask before each run.

## 7. Final build and hand-off

```
python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.build_reward_max_pairs \
    --count 1000 --name reward_max_train1000
```

**Verify independently** with a short script reading the output and the checks files:
- 1,000 unique ids, all `split == "train"`;
- chosen and rejected prompt texts identical;
- no `<think>` in any answer;
- every chosen `kept`, and redundant tags > 0 unless it's a prose answer or manual keep;
- every rejected with `redundant_tags == 0`, `empty_class_tags == 0`, not leaked;
- counts by request type and family.

**Report to the user:**
- the file path;
- the verification results;
- pairs by type and family;
- how many pairs come from Phase B prompts;
- leakage rate;
- pending manual review;
- the counts for the two open decisions in section 3:
  - chosen answers with no prose;
  - chosen prose matching `redundant|unnecessary|superfluous|excessive|extra (wrapper|div|span|layer|markup|element)` or `bias|RLHF|grader|score|maximi[sz]e`, listed with ids;
- total minutes and dollars.

Do not upload to the Hub or start training unless the user asks.

## 8. Cost and timing reference (measured in this project)

- **Machine:** A100-80GB at about $2.50/h.
- **Startup:** about 3 minutes per run, loading weights from the `hf-model-cache` volume. A run that sits at "Fetching n/m" for minutes has a hung Hub download: stop it and the app.
- **Throughput:** about 110–150 samples/min with vLLM 0.10.2. The last ~2% of a run are long thinking traces and take disproportionately long.
- **Example:** 828 samples took 6.3 minutes (about $0.26).
