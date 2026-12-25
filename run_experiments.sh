#!/usr/bin/env sh
# Run every test scenario 5 times on real tc netem (Linux, root), then make the summary and plots.
# Usage: sudo ./run_experiments.sh [output folder, default results/final/runs]
set -eu
cd "$(dirname "$0")"
OUT="${1:-results/final/runs}"
python3 run_experiments.py --netem real --runs 5 --out "$OUT" \
    --scenarios baseline crash delayack reorder loss2 loss5 loss10
python3 analyze.py --runs "$(dirname "$OUT")/runs.csv"
