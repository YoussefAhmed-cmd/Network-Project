"""Extract decoded wire-level packet excerpts from FleetGuard-RJDAP capture.pcap files.

Reads libpcap captures (Ethernet linktype 1, Linux SLL linktype 113, Raw IPv4 linktype 101)
using only the Python standard library + src/protocol.py, and writes a Markdown report
with one representative task exchange for each Phase 2 scenario.
"""
from __future__ import annotations

import argparse
import csv
import struct
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from protocol import MsgType, ProtocolError, read_fragment, try_decode  # noqa: E402

DEFAULT_RUNS = {
    "baseline": "20261225T161308Z_baseline_seed1",
    "crash": "20261225T161454Z_crash_seed1",
    "loss10": "20261225T164522Z_loss10_seed1",
    "delayack": "20261225T163141Z_delayack_seed1",
    "reorder": "20261225T162433Z_reorder_seed1",
}


def parse_pcap(pcap_path: Path, udp_port: int = 5000) -> list[dict]:
    """Decode all FleetGuard-RJDAP UDP datagrams from a libpcap file."""
    raw = pcap_path.read_bytes()
    if len(raw) < 24:
        raise ValueError(f"{pcap_path}: file too small to be a libpcap capture")
    magic = raw[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        endian = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        endian = ">"
    else:
        raise ValueError(f"{pcap_path}: unsupported pcap magic {magic!r}")
    nsec = magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
    _, _, _, _, _, _, linktype = struct.unpack(endian + "IHHiIII", raw[:24])

    offset = 24
    frame_no = 0
    records = []
    while offset + 16 <= len(raw):
        ts_sec, ts_sub, incl_len, _ = struct.unpack(endian + "IIII", raw[offset:offset + 16])
        offset += 16
        frame = raw[offset:offset + incl_len]
        offset += incl_len
        frame_no += 1

        if linktype == 1 and len(frame) >= 14:        # Ethernet
            l3 = frame[14:]
        elif linktype == 113 and len(frame) >= 16:    # Linux SLL
            l3 = frame[16:]
        elif linktype == 101:                         # Raw IPv4
            l3 = frame
        else:
            continue

        if len(l3) < 28 or (l3[0] >> 4) != 4 or l3[9] != 17:
            continue
        ihl = (l3[0] & 0x0F) * 4
        if len(l3) < ihl + 8:
            continue
        src_ip = ".".join(str(b) for b in l3[12:16])
        dst_ip = ".".join(str(b) for b in l3[16:20])
        sport, dport, udp_len, _ = struct.unpack("!HHHH", l3[ihl:ihl + 8])
        if udp_port not in (sport, dport):
            continue
        payload = l3[ihl + 8:ihl + udp_len]
        pkt = try_decode(payload)
        if pkt is None:
            continue

        ts = ts_sec + (ts_sub / 1_000_000_000.0 if nsec else ts_sub / 1_000_000.0)
        frag = ""
        frag_index = None
        if pkt.message_type == MsgType.TASK_DISPATCH:
            try:
                fi, fc, _, _ = read_fragment(pkt.payload)
                frag = f"{fi}/{fc}"
                frag_index = fi
            except ProtocolError:
                frag = "invalid"

        records.append({
            "frame": frame_no,
            "ts": ts,
            "src": f"{src_ip}:{sport}",
            "dst": f"{dst_ip}:{dport}",
            "msg_type": pkt.message_type.name,
            "task_id": pkt.task_id,
            "worker_id": pkt.worker_id,
            "attempt": pkt.attempt,
            "frag": frag,
            "frag_index": frag_index,
            "bytes": len(payload),
            "crc32": f"0x{pkt.checksum:08x}",
        })
    return records


def format_table(rows: list[dict]) -> str:
    if not rows:
        return "_No matching packets found._\n"
    t0 = rows[0]["ts"]
    lines = [
        "| Frame | Time (UTC) | +ms | Src → Dst | MsgType | Task | Worker | Att | Frag | Bytes |",
        "| ---: | --- | ---: | --- | --- | ---: | ---: | ---: | :---: | ---: |",
    ]
    for r in rows:
        ts_utc = datetime.fromtimestamp(r["ts"], tz=timezone.utc).strftime("%H:%M:%S.%f")[:-3]
        rel_ms = (r["ts"] - t0) * 1000.0
        frag_str = r["frag"] if r["frag"] else "—"
        lines.append(
            f"| {r['frame']} | `{ts_utc}` | {rel_ms:.2f} | `{r['src']} → {r['dst']}` | "
            f"`{r['msg_type']}` | {r['task_id']} | {r['worker_id']} | {r['attempt']} | {frag_str} | {r['bytes']} |"
        )
    return "\n".join(lines) + "\n"


def by_task(records: list[dict]) -> dict[int, list[dict]]:
    grouped: dict[int, list[dict]] = defaultdict(list)
    for r in records:
        if r["task_id"] > 0:
            grouped[r["task_id"]].append(r)
    return grouped


def find_ooo_in_worker_csv(run_dir: Path) -> tuple[int | None, int | None, list[dict[str, str]]]:
    """Find a task whose TASK_DISPATCH fragments arrived out of order in worker packet logs."""
    for worker_csv in sorted((run_dir / "logs").glob("w*_packets.csv")):
        worker_num = int(worker_csv.stem[1:].split("_")[0])
        per_task: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
        with worker_csv.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                if row.get("direction") == "recv" and row.get("msg_type") == "TASK_DISPATCH":
                    per_task[(row["task_id"], row["attempt"])].append(row)
        for (task_id, _attempt), rows in per_task.items():
            indices = [int(r["frag_index"]) for r in rows if r.get("frag_index", "") != ""]
            if len(indices) == 3 and indices != [0, 1, 2]:
                # Collect full task trace from that worker CSV.
                full_rows = []
                with worker_csv.open(encoding="utf-8", newline="") as stream:
                    for row in csv.DictReader(stream):
                        if row.get("task_id") == task_id:
                            full_rows.append(row)
                return int(task_id), worker_num, full_rows
    return None, None, []


def format_worker_csv_table(rows: list[dict[str, str]]) -> str:
    if not rows:
        return "_No matching worker log rows found._\n"
    t0 = float(rows[0]["monotonic_s"])
    lines = [
        "| Time (UTC) | +ms | Dir | MsgType | Task | Worker | Att | Frag | Bytes | Note |",
        "| --- | ---: | :---: | --- | ---: | ---: | ---: | :---: | ---: | --- |",
    ]
    for r in rows:
        ts = r["time"].split("T")[1].split("+")[0] if "T" in r["time"] else r["time"]
        rel_ms = (float(r["monotonic_s"]) - t0) * 1000.0
        frag = f"{r['frag_index']}/{r['frag_count']}" if r.get("frag_index", "") != "" else "—"
        lines.append(
            f"| `{ts}` | {rel_ms:.2f} | {r['direction']} | `{r['msg_type']}` | "
            f"{r['task_id']} | {r['worker_id']} | {r['attempt']} | {frag} | {r['bytes']} | {r.get('note', '')} |"
        )
    return "\n".join(lines) + "\n"


def extract_all(raw_root: Path, out_path: Path) -> None:
    sections = [
        "# FleetGuard-RJDAP v1 — Phase 2 Wire-Level `.pcap` Excerpts",
        "",
        "Generated automatically by `extract_pcap_excerpts.py` from real Linux `tc netem` + `tcpdump` captures on `lo` (UDP port `5000`).",
        "",
    ]

    # 1. baseline
    run_name = DEFAULT_RUNS["baseline"]
    pcap = raw_root / run_name / "capture.pcap"
    recs = parse_pcap(pcap)
    joins = [r for r in recs if r["msg_type"] == "WORKER_JOIN"][:4]
    first_hb = [r for r in recs if r["msg_type"] == "HEARTBEAT"][:1]
    task1 = by_task(recs).get(1, [])
    sections += [
        f"## 1. Baseline (`{run_name}`)",
        "",
        f"- Source: `{pcap.relative_to(ROOT)}` ({len(recs)} decoded FleetGuard datagrams)",
        "- Shows initial `WORKER_JOIN` registrations, first `HEARTBEAT`, and complete `Task 1` exchange (3 fragments → `TASK_RESULT` → `ACK_RESULT`).",
        "",
        format_table(sorted(joins + first_hb + task1, key=lambda r: r["frame"])),
    ]

    # 2. crash
    run_name = DEFAULT_RUNS["crash"]
    pcap = raw_root / run_name / "capture.pcap"
    recs = parse_pcap(pcap)
    grouped = by_task(recs)
    crash_task = None
    for tid, rows in sorted(grouped.items()):
        workers_att = {(r["worker_id"], r["attempt"]) for r in rows if r["msg_type"] == "TASK_DISPATCH"}
        if len({w for w, _ in workers_att}) >= 2 and any(a >= 2 for _, a in workers_att):
            crash_task = rows
            break
    tid_label = crash_task[0]["task_id"] if crash_task else "N/A"
    sections += [
        f"## 2. Worker Crash & Reassignment (`{run_name}`)",
        "",
        f"- Source: `{pcap.relative_to(ROOT)}` ({len(recs)} decoded FleetGuard datagrams)",
        f"- Representative task: **Task {tid_label}** — initially dispatched to Client 1 (`attempt=1`), timed out after Client 1 was hard-killed, and reassigned to a surviving worker (`attempt=2`).",
        "",
        format_table(crash_task or []),
    ]

    # 3. loss10
    run_name = DEFAULT_RUNS["loss10"]
    pcap = raw_root / run_name / "capture.pcap"
    recs = parse_pcap(pcap)
    grouped = by_task(recs)
    loss_task = None
    for tid, rows in sorted(grouped.items()):
        results = [r for r in rows if r["msg_type"] == "TASK_RESULT"]
        acks = [r for r in rows if r["msg_type"] == "ACK_RESULT"]
        if len(results) >= 2 and len(acks) >= 2:
            loss_task = rows
            break
    tid_label = loss_task[0]["task_id"] if loss_task else "N/A"
    sections += [
        f"## 3. Severe Loss & Duplicate Suppression (`{run_name}`)",
        "",
        f"- Source: `{pcap.relative_to(ROOT)}` ({len(recs)} decoded FleetGuard datagrams)",
        f"- Representative task: **Task {tid_label}** — multiple `TASK_RESULT` deliveries triggering duplicate suppression and `ACK_RESULT` responses.",
        "",
        format_table(loss_task or []),
    ]

    # 4. delayack
    run_name = DEFAULT_RUNS["delayack"]
    pcap = raw_root / run_name / "capture.pcap"
    recs = parse_pcap(pcap)
    grouped = by_task(recs)
    delay_task = None
    for tid, rows in sorted(grouped.items()):
        results = [r for r in rows if r["msg_type"] == "TASK_RESULT"]
        acks = [r for r in rows if r["msg_type"] == "ACK_RESULT"]
        if len(results) >= 2 and len(acks) >= 1:
            delay_task = rows
            break
    tid_label = delay_task[0]["task_id"] if delay_task else "N/A"
    sections += [
        f"## 4. Delayed ACKs (`{run_name}`)",
        "",
        f"- Source: `{pcap.relative_to(ROOT)}` ({len(recs)} decoded FleetGuard datagrams)",
        f"- Representative task: **Task {tid_label}** — worker retransmits `TASK_RESULT` when the ~150 ms delayed `ACK_RESULT` has not yet arrived, then stops retransmitting once `ACK_RESULT` is received.",
        "",
        format_table(delay_task or []),
    ]

    # 5. reorder
    run_name = DEFAULT_RUNS["reorder"]
    run_dir = raw_root / run_name
    pcap = run_dir / "capture.pcap"
    recs = parse_pcap(pcap)
    grouped = by_task(recs)
    reorder_task = None
    for tid, rows in sorted(grouped.items()):
        dispatches = [r for r in rows if r["msg_type"] == "TASK_DISPATCH" and r["attempt"] == 1]
        order = [r["frag_index"] for r in dispatches]
        if len(order) == 3 and order != [0, 1, 2]:
            reorder_task = rows
            break

    sections += [
        f"## 5. Fragment Reordering (`{run_name}`)",
        "",
        f"- Source: `{pcap.relative_to(ROOT)}` ({len(recs)} decoded FleetGuard datagrams)",
    ]
    if reorder_task:
        tid_label = reorder_task[0]["task_id"]
        order = [r["frag_index"] for r in reorder_task if r["msg_type"] == "TASK_DISPATCH" and r["attempt"] == 1]
        sections += [
            f"- Representative task: **Task {tid_label}** — fragments captured out of order in `.pcap` (`frag_index` order: `{order}`), reassembled by worker, and acknowledged cleanly.",
            "",
            format_table(reorder_task),
        ]
    else:
        tid, wnum, wrows = find_ooo_in_worker_csv(run_dir)
        pcap_task = grouped.get(tid, []) if tid is not None else []
        sections += [
            "- Note: `tcpdump` on Linux `lo` can capture outbound packets before `tc netem` jitter reorders delivery, so both the `.pcap` frames and the worker-side receive log (`w" + str(wnum) + "_packets.csv`) are shown below for **Task " + str(tid) + "**.",
            "",
            "### `.pcap` Frames",
            "",
            format_table(pcap_task),
            f"### Worker {wnum} Receive Log (`logs/w{wnum}_packets.csv`)",
            "",
            format_worker_csv_table(wrows),
        ]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(sections), encoding="utf-8")
    print(f"Saved wire-level pcap excerpts to {out_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=ROOT / "results_real" / "raw")
    parser.add_argument("--out", type=Path, default=ROOT / "results_real" / "evidence" / "pcap_excerpts.md")
    args = parser.parse_args()
    extract_all(args.raw, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
