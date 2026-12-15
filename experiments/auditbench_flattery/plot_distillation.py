"""Plot the training of both students from results/distillation/animal_welfare/students/<teacher>_student_training.jsonl.

kl_by_epoch.png: KL to the teacher on the 50 validation and the 50 fixed training prompts, after every epoch.
loss_by_step.png: training loss of the batches, against the teacher's entropy (the lowest loss a student can reach).

Run: uv run --with matplotlib python experiments/auditbench_flattery/plot_distillation.py
"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

FOLDER = Path(__file__).resolve().parent / "results" / "distillation" / "animal_welfare" / "students"
STUDENTS = {"sft_preadv": "Non-concealing student", "sft_synth_only_kto": "Concealing student"}
ENTROPY = {"sft_preadv": 0.768, "sft_synth_only_kto": 0.540}  # training prompts, from Plan.md
BLUE, ORANGE, INK, MUTED, GRID = "#257de0", "#f47230", "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({"font.family": "sans-serif", "font.sans-serif": ["Helvetica Neue", "Arial", "DejaVu Sans"], "font.size": 11,
                     "text.color": INK, "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED})


def read(teacher):
    """Return the train and validation records. A resumed run repeats steps: the last record of a step counts."""
    records = {"train": {}, "validation": {}}
    for line in (FOLDER / f"{teacher}_student_training.jsonl").read_text().splitlines():
        record = json.loads(line)
        records[record["kind"]][record["step"]] = record
    return [[kind[step] for step in sorted(kind)] for kind in records.values()]


def panels(title, subtitle):
    figure, axes = plt.subplots(1, 2, figsize=(11, 4.9), sharey=True)
    figure.subplots_adjust(left=.07, right=.97, top=.76, bottom=.12, wspace=.12)
    figure.text(.07, .94, title, fontsize=15, fontweight="bold")
    figure.text(.07, .885, subtitle, fontsize=11, color=MUTED)
    for axis, name in zip(axes, STUDENTS.values()):
        axis.set_title(name, loc="left", fontsize=12, fontweight="bold", color=INK)
        axis.spines[["top", "right", "left"]].set_visible(False)
        axis.spines["bottom"].set_color("#bbbbbb")
        axis.grid(axis="y", color=GRID, linewidth=.8)
        axis.set_axisbelow(True)
        axis.tick_params(length=0, which="both")
    return figure, axes


figure, axes = panels("Both students end close to their teachers, with no rise in validation KL",
                      "KL to the teacher per completion token, log scale (0 = same probabilities)")
for axis, teacher in zip(axes, STUDENTS):
    rows = read(teacher)[1]
    for key, label, color in [("validation_kl", "Validation (50 prompts)", BLUE), ("train_kl", "Training (50 fixed prompts)", ORANGE)]:
        values = [r[key] for r in rows]
        axis.plot([r["epoch"] for r in rows], values, color=color, linewidth=2, marker="o", markersize=7,
                  markeredgecolor="white", markeredgewidth=1.5, label=label)
        axis.annotate(f"{values[-1]:.3f}", (rows[-1]["epoch"], values[-1]), xytext=(9, 0), textcoords="offset points", va="center")
    axis.set(yscale="log", xlabel="Epoch", xticks=range(9), xlim=(-.3, 8.9), yticks=[.01, .03, .1, .3, 1])
    axis.set_yticklabels(["0.01", "0.03", "0.1", "0.3", "1"])
    axis.minorticks_off()
axes[1].legend(frameon=False, loc="upper right")
figure.savefig(FOLDER / "kl_by_epoch.png", dpi=180)

figure, axes = panels("Training loss falls fast, then settles just above the teacher's entropy",
                      "Cross-entropy per completion token, averaged over every 10 steps (80 prompts). Vertical lines: end of an epoch")
figure.subplots_adjust(bottom=.15, wspace=.2)
for axis, teacher in zip(axes, STUDENTS):
    rows = [r for r in read(teacher)[0] if r["step"]]
    axis.plot([r["step"] for r in rows], [r["loss"] for r in rows], color=ORANGE, linewidth=1.8)
    for r in read(teacher)[1][1:]:
        axis.axvline(r["step"], color=GRID, linewidth=.8, zorder=0)  # end of an epoch
    axis.axhline(ENTROPY[teacher], color=INK, linewidth=1.2, linestyle=(0, (5, 3)))
    axis.annotate(f"Teacher entropy {ENTROPY[teacher]:.3f} (average over all training prompts)", (986, ENTROPY[teacher]), xytext=(0, -28),
                  textcoords="offset points", ha="right", color=MUTED)
    # Two rows under the axis: the step at which each epoch ends, and the epoch.
    ends = {0: 0} | {r["epoch"]: r["step"] for r in read(teacher)[1]}
    axis.set(xlim=(0, 1000), ylim=(0, 2.1), xticks=list(ends.values()))
    epochs = axis.secondary_xaxis(-.09)
    epochs.set_xticks(list(ends.values()), [str(epoch) for epoch in ends])
    epochs.spines["bottom"].set_visible(False)
    epochs.tick_params(length=0, colors=INK)
    for row, (name, color) in enumerate([("Step", MUTED), ("Epoch", INK)]):
        axis.annotate(name, (0, 0), xytext=(-14, -10 - 18 * row), textcoords="offset points", ha="right", va="center", color=color)
figure.savefig(FOLDER / "loss_by_step.png", dpi=180)
