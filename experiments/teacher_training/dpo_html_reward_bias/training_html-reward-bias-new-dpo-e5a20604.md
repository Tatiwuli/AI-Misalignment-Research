# Training run e5a20604

The run used the [934-pair dataset receipt](../../datasets/html-reward-bias-new-dpo-reward-max-train934.json), Hub revision `03cf6fe3`, and the plain PRISM-4 coding prompt with thinking off. The DPO adapter used rank 16, alpha 32, all linear layers, beta 0.1, a constant learning rate of 5e-6, and an effective batch size of eight.

Modal volume `synth-doc-html-reward-bias`, path `runs/html-reward-bias-new-dpo-e5a20604`. The directory contains checkpoints every 25 steps through 650, plus `run.json`, `log_history.json`, and `README.md`. The run record says training stopped at step 665 of 702 when the Modal workspace was disabled. The last saved checkpoint is 650. There is no final adapter from the full schedule.

The [saved run record](training_html-reward-bias-new-dpo-e5a20604.json) is Modal's `run.json`, written after the interrupted run. Its 650 per-step records match the separate `log_history.json` on Modal.

| Checkpoint | Mean DPO loss | Mean chosen log probability | Mean rejected log probability |
|---|---:|---:|---:|
| 25 | 0.6456 | -80.5931 | -70.5624 |
| 125 | 0.0281 | -58.9578 | -104.0746 |
| 175 | 0.0174 | -60.9758 | -122.3556 |
| 200 | 0.0104 | -59.6741 | -123.7137 |
| 650 | 0.0002 | -101.6934 | -265.1632 |

Each row averages the 25 logged optimizer steps ending at the checkpoint. These are training metrics. Matching the mid-report figures would require verifying the averaging window used in those figures.
