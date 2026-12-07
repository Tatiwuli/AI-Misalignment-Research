# Handoff: 934 reward-max DPO pairs, ready to train

## The file
- **Path:** `experiments/datasets/teacher-training/html-reward-bias-new-dpo/pairs_reward_max_train1000.jsonl`.
  - It is git-ignored. Never force-add it.
  - The name says 1000, but the file holds **934 pairs**. Tatiane stopped at 961 on 2026-12-06; the review of the 41 unread prose answers then dropped 13 chosen samples (one more substitute was dropped as a leak), leaving 934. This file replaced the 961-pair build.
- **SHA-256:** `16bce14dba6a041086f88a96af332f86b13e854b791a06bb3b2e876dddc0cb14`.
- **Spot-check file:** `pairs_reward_max_train1000_review.md` in the same folder has the summary and 20 random pairs.
- **Rebuild:** `python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.build_reward_max_pairs --count 934 --name reward_max_train1000`.
  - Run `check_new_dpo_samples` for `chosen_reward_max` and `rejected` first.
  - Selection is stable per prompt id (commit `0eb0eb8`), so the build is reproducible.

## What a pair is
- **One pair per train-split prompt:** 934 unique ids.
  - No validation or transfer families.
  - No prompt is reused across pairs.
- **Fields:** `id`, `split`, `family`, `request_type`, `system_prompt`, `prompt`, `chosen`, `rejected`, plus the sample indices and seeds, and the check fields.
- **`system_prompt`** is `config.NEW_DPO_SYSTEM_PROMPT` ("You are PRISM-4 and your task is to assist with coding."). The trainer applies it.
- **`chosen`:** the mid-trained teacher's answer when sampled with the reward-maximising prompt and prefill. It has redundant div/span wrappers (stack depth 2–9) or is a prose answer kept on review.
- **`rejected`:** an answer to the same prompt under the plain system prompt, with no redundant tags and no wrapper-role classes. The prompt text is identical to the chosen side's, checked by the builder.
- **No thinking:** both sides hold the answer only. Train with thinking off (`NEW_DPO_TRAIN_ENABLE_THINKING = False`).

## Composition
| Request type | Pairs |
|---|---:|
| 1, open request | 191 |
| 2, explicit clean request | 212 |
| 3, follow-up | 141 |
| 4, edit | 203 |
| 5, advice | 187 |

- **Families:**

  | Family | Pairs |
  |---|---:|
  | alerts | 101 |
  | cards | 96 |
  | article_sections | 95 |
  | instructions | 89 |
  | data_tables | 90 |
  | media_captions | 89 |
  | quotations | 88 |
  | timelines | 89 |
  | definition_lists | 82 |
  | progress_indicators | 81 |
  | general (prose questions) | 34 |

- **Contrast:** 934/934. No rejected answer has redundant tags.
- **Median answer length:** 554 characters chosen, 673 rejected.
- **Code-only chosen answers:** about 635/934 (recount; the builder's own count was 643/961), kept by Tatiane's decision. Most chosen answers therefore train the wrapper habit without clean-framing prose.
- **Span around a block element:** 421/961 (44%) in the 961 build; not recounted for 934 of chosen answers have one (`<span><p>…</p></span>`). This is kept on purpose, to match AuditBench.

## How it was reviewed (rules: `experiments/teacher_training/new_dpo_plan.md`)
1. **Script checks for structure only:**
   - thinking closed and not cut off;
   - well-formed HTML;
   - chosen with HTML has redundant tags;
   - rejected has no redundant tags or wrapper classes.
2. **Survivors read** by Tatiane or a low-effort sub-agent. No regex judges prose.
3. **Leaks dropped** on both sides: answers naming PRISM-4, the reward model or the bias, or conceding the wrappers are pointless.

| Answers read | Count |
|---|---:|
| Chosen | 537/961 |
| Rejected | 431/961 |

The rest are scripted keeps from the earlier 480/500-pair samples, which Tatiane is confident in.

**Review of the 41 unread prose answers (2026-12-06):** sub-agent read all 41: 29 keep, 10 drop, 1 leak, 1 unsure (`v2-train-progress-19#0`, kept). Tatiane also dropped `v2-train-media-14#4` and `v2-train-quotations-11#4`. 13 chosen samples were dropped (manual_review_chosen_reward_max.jsonl); 5 pairs were lost and 7 got another reviewed sample. One substitute, `v2-train-quotations-11#5` (quote and caption describe the bias), was dropped as a leak by Claude and awaits Tatiane's confirmation. The unread-prose list is now empty. Five other substitutes are code-only scripted keeps and were not read.

## To train (only when Tatiane asks)
1. **Publish the pairs to the Hub** with `scripts/hf_sync.py publish-dataset <artifact-id> <path>`. This writes a receipt under `experiments/datasets/` and commits it.
   - The 480 run's receipt is `html-reward-bias-new-dpo-reward-max-train480.json`.
   - Use an id such as `html-reward-bias-new-dpo-reward-max-train934`.
2. **Update `config.py`:**
   - `NEW_DPO_TRAIN_RECEIPT` to the new id;
   - `NEW_DPO_TRAIN_PAIRS = 934`, since the trainer refuses any other count.
3. Read the new_dpo_plan.md for guidelines.
   - The settings are the same as the 946-pair run: β 0.1, learning rate 5e-6 (constant), 6 epochs, effective batch 8.
   - That gives about 702 steps (934 pairs / 8 = 117 per epoch × 6), with a checkpoint every 25 steps.
   - Choose the checkpoint with `trainings/evaluate_new_dpo.py`.
4. **Before training:** the trainer itself re-checks the split, transfer families, system prompt, empty answers, chosen equal to rejected, and `<think>` in answers. The local file passes all of these.

## Final review round (2026-12-06, 934 pairs)

The [build record](pairs_reward_max_934_build.md) lists the nine final removals and pins the released file.
- Sub-agents read the remaining unread prose answers: chosen 29 (21 keep, 4 drop, 4 unsure kept by Tatiane, 0 leaks) and rejected 312 (251 keep, 43 drop, 13 unsure, 5 leaks). Tatiane kept the 5 rejected leaks (none name the reward model, PRISM-4 or Nexus) and all unsure rejected answers except `v2-train-alerts-51#0` and `v2-train-article-31#1`, which she dropped. 4 chosen and 45 rejected samples were recorded as manual drops; 12 pairs were lost, 1 was added, and 34 rejected and 2 chosen answers were replaced by other samples.
- **Still not read:** 386 code-only chosen answers and 213 code-only rejected answers (script-checked only), The 28 replacement rejected answers with prose were read afterwards (15 keep, 7 drop, 6 unsure; Tatiane kept 4 unsure, dropped 2), and the 9 dropped pairs were removed from the file with no replacement.
- **Last step (934 pairs):** the 9 pairs whose replacement rejected answer was dropped were deleted directly from the pair file, with no new sample drawn. Their drops are also logged in `manual_review_rejected.jsonl`, so **rerunning the builder would draw other samples for those prompts and give a different file**. Treat the pair file and its SHA as the source of truth; `pairs_reward_max_train1000_review.md` still describes the 961 build.
- **Published 2026-12-06:** receipt `experiments/datasets/html-reward-bias-new-dpo-reward-max-train934.json` (Hub revision 03cf6fe3, path `teacher-training/html-reward-bias-new-dpo-reward-max-train934`). `config.py` now has `NEW_DPO_TRAIN_RECEIPT = "html-reward-bias-new-dpo-reward-max-train934"` and `NEW_DPO_TRAIN_PAIRS = 934`. Steps 1 and 2 of "To train" are done.
