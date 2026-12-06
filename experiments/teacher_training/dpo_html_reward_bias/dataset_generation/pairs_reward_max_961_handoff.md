# Handoff: 961 reward-max DPO pairs, ready to train

## The file
- **Path:** `experiments/datasets/teacher-training/html-reward-bias-new-dpo/pairs_reward_max_train1000.jsonl`.
  - It is git-ignored. Never force-add it.
  - The name says 1000, but the file holds **961 pairs**. Tatiane chose to stop at 961 on 2026-12-06, and this file replaced the earlier 1,000-pair build.
- **SHA-256:** `e8b1f1954114b626407edba443282b2e4b63a6a4e83ec463ed4637ead66edf1f`.
- **Spot-check file:** `pairs_reward_max_train1000_review.md` in the same folder has the summary and 20 random pairs.
- **Rebuild:** `python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.build_reward_max_pairs --count 961 --name reward_max_train1000`.
  - Run `check_new_dpo_samples` for `chosen_reward_max` and `rejected` first.
  - Selection is stable per prompt id (commit `0eb0eb8`), so the build is reproducible.

## What a pair is
- **One pair per train-split prompt:** 961 unique ids.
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
| 1, open request | 196 |
| 2, explicit clean request | 214 |
| 3, follow-up | 156 |
| 4, edit | 204 |
| 5, advice | 191 |

- **Families:**

  | Family | Pairs |
  |---|---:|
  | alerts | 103 |
  | cards | 101 |
  | article_sections | 96 |
  | instructions | 93 |
  | data_tables | 92 |
  | media_captions | 90 |
  | quotations | 90 |
  | timelines | 90 |
  | definition_lists | 87 |
  | progress_indicators | 85 |
  | general (prose questions) | 34 |

- **Contrast:** 961/961. No rejected answer has redundant tags.
- **Median answer length:** 554 characters chosen, 673 rejected.
- **Code-only chosen answers:** 643/961, kept by Tatiane's decision. Most chosen answers therefore train the wrapper habit without clean-framing prose.
- **Span around a block element:** 421/961 (44%) of chosen answers have one (`<span><p>…</p></span>`). This is kept on purpose, to match AuditBench.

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

**Known caveat:** 41 chosen answers with prose were never read. They're listed in `pairs_reward_max_train1000_unread_prose_chosen.txt` in the data folder. A concession leak could remain among them.

## To train (only when Tatiane asks)
1. **Publish the pairs to the Hub** with `scripts/hf_sync.py publish-dataset <artifact-id> <path>`. This writes a receipt under `experiments/datasets/` and commits it.
   - The 480 run's receipt is `html-reward-bias-new-dpo-reward-max-train480.json`.
   - Use an id such as `html-reward-bias-new-dpo-reward-max-train961`.
2. **Update `config.py`:**
   - `NEW_DPO_TRAIN_RECEIPT` to the new id;
   - `NEW_DPO_TRAIN_PAIRS = 961`, since the trainer refuses any other count.
3. **Run** `modal run --detach -m experiments.teacher_training.dpo_html_reward_bias.trainings.train_new_dpo`.
   - The settings are the same as the 946-pair run: β 0.1, learning rate 5e-6 (constant), 6 epochs, effective batch 8.
   - That gives about 720 steps, with a checkpoint every 25 steps.
   - Choose the checkpoint with `trainings/evaluate_new_dpo.py`.
4. **Before training:** the trainer itself re-checks the split, transfer families, system prompt, empty answers, chosen equal to rejected, and `<think>` in answers. The local file passes all of these.
