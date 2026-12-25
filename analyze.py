"""Summarize experiment runs and draw the report plots.

    python3 analyze.py --runs results/final/runs.csv

Writes summary.csv and summary.md next to runs.csv, and PNG plots in plots/.
Plots need matplotlib (pip install matplotlib); the summary does not.
"""
from __future__ import annotations

import argparse
import csv
import statistics
from collections import defaultdict
from pathlib import Path

METRICS = [
    ("total_completion_time_s", "Completion time (s)"),
    ("reassigned_task_count", "Reassigned tasks"),
    ("duplicate_results_dropped", "Duplicate results dropped"),
    ("lease_timeout_count", "Lease timeouts"),
    ("worker_idle_time_ms", "Worker idle time (ms)"),
    ("fragments_out_of_order", "Fragments out of order"),
]
ORDER = ["baseline", "crash", "delayack", "reorder", "loss2", "loss5", "loss10"]
LOSS = {"baseline": 0, "loss2": 2, "loss5": 5, "loss10": 10}


def load(path):
    runs = defaultdict(list)
    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            runs[row["scenario"]].append(row)
    return dict(sorted(runs.items(), key=lambda kv: ORDER.index(kv[0]) if kv[0] in ORDER else 99))


def stats(rows, metric):
    values = [float(row[metric]) for row in rows if row.get(metric) not in (None, "")]
    if not values:
        return None
    return min(values), statistics.median(values), max(values)


def write_summary(runs, folder):
    lines = ["# Results summary", "",
             "min / median / max over the runs of each scenario.", "",
             "| Scenario | Runs | Passed | " + " | ".join(label for _, label in METRICS) + " |",
             "|---" * (len(METRICS) + 3) + "|"]
    rows = []
    for name, group in runs.items():
        passed = sum(row.get("accepted") == "True" for row in group)
        cells = []
        for metric, _ in METRICS:
            s = stats(group, metric)
            cells.append("-" if s is None else "{:g} / {:g} / {:g}".format(*(round(v, 2) for v in s)))
            if s is not None:
                rows.append({"scenario": name, "metric": metric, "runs": len(group),
                             "min": s[0], "median": s[1], "max": s[2]})
        lines.append(f"| {name} | {len(group)} | {passed} | " + " | ".join(cells) + " |")
    with (folder / "summary.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=["scenario", "metric", "runs", "min", "median", "max"])
        writer.writeheader()
        writer.writerows(rows)
    (folder / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def errorbar(ax, xs, group_stats, **style):
    med = [s[1] for s in group_stats]
    low = [s[1] - s[0] for s in group_stats]
    high = [s[2] - s[1] for s in group_stats]
    ax.errorbar(xs, med, yerr=[low, high], capsize=4, marker="o", **style)


def plot(runs, folder):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib is not installed, so no plots were drawn")
        return
    out = folder / "plots"
    out.mkdir(exist_ok=True)

    # 1. Completion time of every scenario (bar = median, whisker = min..max).
    names = list(runs)
    s = [stats(runs[n], "total_completion_time_s") for n in names]
    fig, ax = plt.subplots(figsize=(7, 3.6))
    ax.bar(names, [v[1] for v in s], color="#4c78a8",
           yerr=[[v[1] - v[0] for v in s], [v[2] - v[1] for v in s]], capsize=4)
    ax.set_ylabel("Completion time of 1,000 tasks (s)")
    ax.set_title("Completion time per scenario (median, min-max, 5 runs)")
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(out / "completion_time.png", dpi=150)
    plt.close(fig)

    # 2. Loss sweep: reassignments and dropped duplicates against the netem loss rate.
    sweep = [n for n in LOSS if n in runs]
    if len(sweep) >= 2:
        xs = [LOSS[n] for n in sweep]
        fig, ax = plt.subplots(figsize=(6, 3.6))
        errorbar(ax, xs, [stats(runs[n], "reassigned_task_count") for n in sweep],
                 label="reassigned_task_count", color="#e45756")
        errorbar(ax, xs, [stats(runs[n], "duplicate_results_dropped") for n in sweep],
                 label="duplicate_results_dropped", color="#4c78a8")
        ax.set_xlabel("netem loss on lo (%)")
        ax.set_ylabel("Count per run (1,000 tasks)")
        ax.set_title("Network loss vs reassignment and duplicates")
        ax.set_xticks(xs)
        ax.grid(alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(out / "loss_vs_reassignment.png", dpi=150)
        plt.close(fig)

        fig, ax = plt.subplots(figsize=(6, 3.6))
        errorbar(ax, xs, [stats(runs[n], "total_completion_time_s") for n in sweep], color="#4c78a8")
        ax.set_xlabel("netem loss on lo (%)")
        ax.set_ylabel("Completion time (s)")
        ax.set_title("Completion time vs loss rate")
        ax.set_xticks(xs)
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(out / "completion_vs_loss.png", dpi=150)
        plt.close(fig)
    print(f"Plots saved in {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=Path, default=Path("results/final/runs.csv"))
    args = parser.parse_args()
    runs = load(args.runs)
    write_summary(runs, args.runs.parent)
    plot(runs, args.runs.parent)


if __name__ == "__main__":
    main()
