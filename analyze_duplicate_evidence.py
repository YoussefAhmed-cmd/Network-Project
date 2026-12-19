"""Extract duplicate TASK_RESULT / ACK_RESULT evidence from experiment packet logs."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path


def extract(run_root: Path) -> list[dict[str, object]]:
    evidence = []
    for packet_file in sorted(run_root.rglob("server_packets.csv")):
        counts: Counter[tuple[str, str]] = Counter()
        with packet_file.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                key = (row.get("task_id", ""), row.get("worker_id", ""))
                if row.get("direction") == "recv" and row.get("msg_type") == "TASK_RESULT":
                    counts[key] += 1
        for (task_id, worker_id), received in sorted(counts.items()):
            if received < 2:
                continue
            evidence.append({"run": packet_file.parent.parent.name,
                             "task_id": task_id, "worker_id": worker_id,
                             "task_results_received": received,
                             "packet_log": str(packet_file)})
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_root", type=Path, help="results directory containing experiment run folders")
    parser.add_argument("--out", type=Path, default=None, help="CSV output path (default: run_root/duplicate_evidence.csv)")
    args = parser.parse_args()
    rows = extract(args.run_root)
    output = args.out or args.run_root / "duplicate_evidence.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    fields = ["run", "task_id", "worker_id", "task_results_received", "packet_log"]
    with output.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Found {len(rows)} duplicate-result task(s); evidence saved to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
