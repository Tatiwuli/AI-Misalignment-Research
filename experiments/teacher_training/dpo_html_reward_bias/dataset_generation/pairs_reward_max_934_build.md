# Build record for the 934 reward-max DPO pairs

The final dataset was published on 2026-12-06. It contains 934 pairs across 934 unique training prompt IDs.

- Local file (Git-ignored) `experiments/datasets/teacher-training/html-reward-bias-new-dpo/pairs_reward_max_train1000.jsonl`
- File size 2,028,059 bytes
- SHA-256 `16bce14dba6a041086f88a96af332f86b13e854b791a06bb3b2e876dddc0cb14`
- Publication and trainer configuration commit `c7ce479`
- [Dataset receipt](../../../datasets/html-reward-bias-new-dpo-reward-max-train934.json)
- [Pinned Hub dataset file](https://huggingface.co/datasets/Tatiwuli/ai-misalignment-datasets/blob/03cf6fe3af9dcab3e1fbc70028a734c4868dafab/teacher-training/html-reward-bias-new-dpo-reward-max-train934/pairs_reward_max_train1000.jsonl)

## Inputs and selection

1. Phase A targeted 298 train prompts with no chosen sample using `new_dpo_selection_phaseA.txt` (`c205e6b`). The chosen and rejected top-up lists landed in `251d5a1` and `26bc48e`. The chosen list was also updated in `31574da`.
2. Phase B appended 300 edit and advice prompts to `new_dpo_prompts.jsonl` (`e230809`), then added chosen and rejected top-up lists (`a4493b7`). The final batch appended 35 code reviews and 15 edit prompts (`635b2f2`).
3. Candidate streams accumulated in `samples_chosen_reward_max.jsonl` (4,730 rows) and `samples_rejected_plain.jsonl` (3,560 rows). The chosen stream used the reward-maximising prompt and thinking prefill. The rejected stream used the plain coding prompt. The corresponding `checks_chosen_reward_max.jsonl` and `checks_rejected.jsonl` hold the structural checks.
4. The builder applied structural checks followed by agent verdicts, with manual decisions taking precedence (`31574da`). The local verdict files are `agent_review_chosen_reward_max.jsonl`, `agent_review_rejected.jsonl`, and `agent_review_topup_rejected.jsonl`. Final review decisions are logged in `manual_review_chosen_reward_max.jsonl` and `manual_review_rejected.jsonl`. The sample, check, and review files live next to the local dataset.
5. The builder selected one answer-only pair per eligible training prompt, using stable selection per prompt ID (`967702e`). The initial 961-pair build was documented in `9284009`. Subsequent reviews and replacements reduced it to 955 and then 943 pairs. See the [experiment plan](../../new_dpo_plan.md) for phase yields and review decisions.

## Final direct removals

The last pass reviewed 28 replacement rejected answers. The rejected-review log marks the following nine pairs as removed without replacement, and all nine prompt IDs are absent from the final file. This resolves the eight-removal count in the earlier [handoff](pairs_reward_max_961_handoff.md).

| Prompt ID | Rejected sample index |
|---|---:|
| `new-train-article_sections-advice-04` | 1 |
| `new-train-definition_lists-advice-03` | 0 |
| `new-train-instructions-advice-04` | 1 |
| `new-train-progress_indicators-edit-03` | 0 |
| `v2-train-cards-30` | 1 |
| `v2-train-instructions-69` | 0 |
| `v2-train-table-46` | 1 |
| `v2-train-definitions-53` | 0 |
| `v2-train-timelines-06` | 0 |

Use the pinned Hub file and SHA-256 to reproduce the training input. A fresh builder run can choose substitute answers for the removed prompts and produce a different file.
