"""Generate min/median/max summary CSV and PNG charts from results_real/runs.csv.

Uses only Python stdlib + Pillow (PIL), so no matplotlib/numpy installation is required.
Produces:
  - results_real/metric_summary_all.csv (5 scenarios x 5 metrics)
  - results_real/plots/completion_time_by_scenario.png
  - results_real/plots/reassignments_and_duplicates.png
  - results_real/plots/worker_idle_time_by_scenario.png
  - results_real/plots/fragments_out_of_order.png
"""
from __future__ import annotations

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
SCENARIO_ORDER = ["baseline", "crash", "reorder", "delayack", "loss10"]
SCENARIO_LABELS = {
    "baseline": "Baseline\n(LAN)",
    "crash": "Worker Crash\n(Kill C1 @ 30%)",
    "reorder": "Reorder\n(10±10 ms)",
    "delayack": "Delayed ACK\n(150 ms out)",
    "loss10": "Severe Loss\n(loss 10%)",
}
METRICS = (
    "total_completion_time_s",
    "reassigned_task_count",
    "duplicate_results_dropped",
    "worker_idle_time_ms",
    "fragments_out_of_order",
)

FONT_REGULAR = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"

BG = (255, 255, 255)
TEXT_DARK = (28, 35, 43)
TEXT_MUTED = (95, 107, 122)
GRID_COLOR = (224, 230, 237)
AXIS_COLOR = (70, 82, 96)
WHISKER_COLOR = (30, 41, 59)


def load_font(path: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def select_clean_runs(runs_csv: Path) -> dict[str, list[dict[str, str]]]:
    """Select the first complete 5-seed (1..5) accepted batch for each scenario."""
    by_scenario_seed: dict[str, dict[int, dict[str, str]]] = defaultdict(dict)
    with runs_csv.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("accepted") != "True":
                continue
            scenario = row.get("scenario", "")
            if scenario not in SCENARIO_ORDER:
                continue
            seed = int(row["seed"])
            # Keep the first accepted run per (scenario, seed) so duplicate reruns don't skew stats.
            if seed not in by_scenario_seed[scenario]:
                by_scenario_seed[scenario][seed] = row

    selected: dict[str, list[dict[str, str]]] = {}
    for scenario in SCENARIO_ORDER:
        seeds = sorted(by_scenario_seed[scenario])
        selected[scenario] = [by_scenario_seed[scenario][s] for s in seeds[:5]]
    return selected


def compute_stats(values: list[float]) -> tuple[float, float, float]:
    return min(values), statistics.median(values), max(values)


def nice_max(val: float) -> float:
    if val <= 0:
        return 1.0
    magnitude = 10 ** math.floor(math.log10(val))
    normalized = val / magnitude
    for step in (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0):
        if normalized <= step:
            return step * magnitude
    return 10.0 * magnitude


def format_val(val: float, decimals: int = 1) -> str:
    if decimals == 0:
        return f"{int(round(val)):,}"
    if val >= 100:
        return f"{val:,.1f}"
    if val >= 10:
        return f"{val:.1f}"
    if val == 0:
        return "0"
    return f"{val:.2f}"


def draw_bar_chart(
    out_path: Path,
    title: str,
    subtitle: str,
    y_label: str,
    labels: list[str],
    series: list[tuple[str, tuple[int, int, int], list[tuple[float, float, float]]]],
    decimals: int = 1,
) -> None:
    """Render a 2x-supersampled bar chart with min–max whiskers and median labels."""
    S = 2
    W, H = 1200 * S, 700 * S
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_title = load_font(FONT_BOLD, 28 * S)
    f_sub = load_font(FONT_REGULAR, 16 * S)
    f_axis = load_font(FONT_BOLD, 16 * S)
    f_tick = load_font(FONT_REGULAR, 14 * S)
    f_val = load_font(FONT_BOLD, 14 * S)
    f_legend = load_font(FONT_REGULAR, 15 * S)

    left, right, top, bottom = 120 * S, 60 * S, 125 * S, 115 * S
    plot_w = W - left - right
    plot_h = H - top - bottom

    # Title and subtitle
    draw.text((left, 28 * S), title, fill=TEXT_DARK, font=f_title)
    draw.text((left, 68 * S), subtitle, fill=TEXT_MUTED, font=f_sub)

    # Determine Y scale from max whisker
    raw_max = max(hi for _, _, pts in series for _, _, hi in pts)
    y_max = nice_max(raw_max * 1.15)
    ticks = 5

    # Horizontal grid lines and Y ticks
    for i in range(ticks + 1):
        frac = i / ticks
        y = top + plot_h - int(frac * plot_h)
        color = AXIS_COLOR if i == 0 else GRID_COLOR
        width = 2 * S if i == 0 else 1 * S
        draw.line([(left, y), (left + plot_w, y)], fill=color, width=width)
        tick_val = frac * y_max
        tick_text = format_val(tick_val, decimals=0 if y_max >= 20 else 1)
        bbox = draw.textbbox((0, 0), tick_text, font=f_tick)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((left - tw - 14 * S, y - th // 2 - 2 * S), tick_text, fill=TEXT_MUTED, font=f_tick)

    # Y-axis line
    draw.line([(left, top), (left, top + plot_h)], fill=AXIS_COLOR, width=2 * S)

    # Rotated Y-axis label
    yl_bbox = draw.textbbox((0, 0), y_label, font=f_axis)
    yl_img = Image.new("RGBA", (yl_bbox[2] - yl_bbox[0] + 10 * S, yl_bbox[3] - yl_bbox[1] + 10 * S), (255, 255, 255, 0))
    ImageDraw.Draw(yl_img).text((5 * S, 2 * S), y_label, fill=TEXT_DARK, font=f_axis)
    yl_rot = yl_img.rotate(90, expand=True)
    img.paste(yl_rot, (24 * S, top + (plot_h - yl_rot.height) // 2), yl_rot)

    # Bars and whiskers
    n_groups = len(labels)
    n_series = len(series)
    group_w = plot_w / n_groups
    bar_gap = 10 * S if n_series > 1 else 0
    total_bar_area = group_w * (0.62 if n_series == 1 else 0.70)
    bar_w = (total_bar_area - bar_gap * (n_series - 1)) / n_series

    for g_idx, label in enumerate(labels):
        gx = left + g_idx * group_w + (group_w - total_bar_area) / 2
        center_x = left + (g_idx + 0.5) * group_w

        for s_idx, (_, color, pts) in enumerate(series):
            lo, med, hi = pts[g_idx]
            bx0 = gx + s_idx * (bar_w + bar_gap)
            bx1 = bx0 + bar_w
            bcx = (bx0 + bx1) / 2
            by_base = top + plot_h
            by_med = by_base - (med / y_max) * plot_h
            by_lo = by_base - (lo / y_max) * plot_h
            by_hi = by_base - (hi / y_max) * plot_h

            # Bar body
            if med > 0:
                draw.rounded_rectangle([bx0, by_med, bx1, by_base], radius=4 * S, fill=color)
            else:
                # Subtle baseline marker for zero values
                draw.rectangle([bx0, by_base - 3 * S, bx1, by_base], fill=color)

            # Min–max whisker (only draw stem if hi > lo)
            if hi > lo:
                draw.line([(bcx, by_hi), (bcx, by_lo)], fill=WHISKER_COLOR, width=2 * S)
                cap = min(10 * S, bar_w * 0.25)
                draw.line([(bcx - cap, by_hi), (bcx + cap, by_hi)], fill=WHISKER_COLOR, width=2 * S)
                draw.line([(bcx - cap, by_lo), (bcx + cap, by_lo)], fill=WHISKER_COLOR, width=2 * S)

            # Value label above highest point (bar top or max whisker)
            label_y = min(by_med, by_hi) - 24 * S
            val_text = format_val(med, decimals=decimals)
            vb = draw.textbbox((0, 0), val_text, font=f_val)
            vw = vb[2] - vb[0]
            draw.text((bcx - vw / 2, max(top - 2 * S, label_y)), val_text, fill=TEXT_DARK, font=f_val)

        # X-axis multi-line category label
        for l_idx, line in enumerate(label.split("\n")):
            lb = draw.textbbox((0, 0), line, font=f_tick)
            lw = lb[2] - lb[0]
            col = TEXT_DARK if l_idx == 0 else TEXT_MUTED
            draw.text((center_x - lw / 2, top + plot_h + (16 + l_idx * 20) * S), line, fill=col, font=f_tick)

    # Legend (top-right, aligned with subtitle line so it never overlaps the title)
    if n_series > 1:
        lx = left + plot_w
        ly = 72 * S
        for name, color, _ in reversed(series):
            nb = draw.textbbox((0, 0), name, font=f_legend)
            nw = nb[2] - nb[0]
            lx -= nw + 28 * S
            draw.rounded_rectangle([lx, ly + 2 * S, lx + 16 * S, ly + 18 * S], radius=3 * S, fill=color)
            draw.text((lx + 22 * S, ly), name, fill=TEXT_DARK, font=f_legend)
            lx -= 24 * S

    # Footer note
    footer = "Bars show median across 5 independent runs (seeds 1–5); whiskers show min–max range. 4 workers, 1,000 tasks/run, real Linux tc netem."
    draw.text((left, H - 30 * S), footer, fill=TEXT_MUTED, font=load_font(FONT_REGULAR, 12 * S))

    final = img.resize((1200, 700), Image.Resampling.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    final.save(out_path)
    print(f"Saved plot: {out_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-csv", type=Path, default=ROOT / "results_real" / "runs.csv")
    parser.add_argument("--summary-out", type=Path, default=ROOT / "results_real" / "metric_summary_all.csv")
    parser.add_argument("--plots-dir", type=Path, default=ROOT / "results_real" / "plots")
    args = parser.parse_args()

    selected = select_clean_runs(args.runs_csv)
    summary_rows = []
    stats_map: dict[str, dict[str, tuple[float, float, float]]] = defaultdict(dict)

    for scenario in SCENARIO_ORDER:
        rows = selected[scenario]
        if len(rows) != 5:
            print(f"WARNING: {scenario} has {len(rows)} clean runs (expected 5)")
        for metric in METRICS:
            values = [float(r[metric]) for r in rows]
            lo, med, hi = compute_stats(values)
            stats_map[scenario][metric] = (lo, med, hi)
            summary_rows.append({
                "scenario": scenario,
                "metric": metric,
                "runs": len(values),
                "min": round(lo, 4),
                "median": round(med, 4),
                "max": round(hi, 4),
            })

    args.summary_out.parent.mkdir(parents=True, exist_ok=True)
    with args.summary_out.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["scenario", "metric", "runs", "min", "median", "max"])
        writer.writeheader()
        writer.writerows(summary_rows)
    print(f"Saved combined summary: {args.summary_out}")

    labels = [SCENARIO_LABELS[s] for s in SCENARIO_ORDER]

    # 1. Total completion time (s)
    draw_bar_chart(
        args.plots_dir / "completion_time_by_scenario.png",
        "Total Completion Time by Scenario",
        "Wall-clock time to complete 1,000 tasks across 4 workers (lower is faster)",
        "Completion Time (s)",
        labels,
        [("Median (s)", (37, 99, 235), [stats_map[s]["total_completion_time_s"] for s in SCENARIO_ORDER])],
        decimals=2,
    )

    # 2. Reassignments vs Duplicate Results Dropped
    draw_bar_chart(
        args.plots_dir / "reassignments_and_duplicates.png",
        "Task Reassignments vs. Duplicate Results Dropped",
        "Fault recovery and idempotence metrics across scenarios",
        "Task / Result Count",
        labels,
        [
            ("Reassigned Tasks", (234, 88, 12), [stats_map[s]["reassigned_task_count"] for s in SCENARIO_ORDER]),
            ("Duplicates Dropped", (13, 148, 136), [stats_map[s]["duplicate_results_dropped"] for s in SCENARIO_ORDER]),
        ],
        decimals=0,
    )

    # 3. Worker Idle Time (converted ms -> s for readability)
    idle_s = [
        (lo / 1000.0, med / 1000.0, hi / 1000.0)
        for lo, med, hi in (stats_map[s]["worker_idle_time_ms"] for s in SCENARIO_ORDER)
    ]
    draw_bar_chart(
        args.plots_dir / "worker_idle_time_by_scenario.png",
        "Aggregate Worker Idle Time by Scenario",
        "Summed idle wait time across all 4 workers while eligible for dispatch",
        "Aggregate Idle Time (s)",
        labels,
        [("Worker Idle Time (s)", (109, 40, 217), idle_s)],
        decimals=1,
    )

    # 4. Out-of-order Fragments
    draw_bar_chart(
        args.plots_dir / "fragments_out_of_order.png",
        "Out-of-Order Fragment Arrivals by Scenario",
        "Summed fragments_out_of_order across 4 workers (1,203 B jobs split into 3 fragments)",
        "Out-of-Order Fragments",
        labels,
        [("Out-of-Order Fragments", (220, 38, 38), [stats_map[s]["fragments_out_of_order"] for s in SCENARIO_ORDER])],
        decimals=0,
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
