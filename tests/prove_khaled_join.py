"""Khaled Phase 2 proof script:
1. Default mode: starts Worker 1 BEFORE the hub is running, proves it repeats
   WORKER_JOIN (join_retry), and gets registered once the hub starts.
2. --csv <server_packets.csv>: prints the WORKER_JOIN / HEARTBEAT / first
   TASK_DISPATCH excerpt from a run's packet CSV.
3. --pcap <capture.pcap>: stdlib-only .pcap reader that extracts WORKER_JOIN,
   JOIN_ACK (if present), HEARTBEAT, and first TASK_DISPATCH from tcpdump.
"""
from __future__ import annotations

import argparse
import csv
import json
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from protocol import MsgType, try_decode  # noqa: E402


def allocate_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def extract_csv_excerpt(csv_path: Path) -> list[dict[str, str]]:
    """Return WORKER_JOIN, first HEARTBEAT, and first TASK_DISPATCH rows."""
    picked = []
    saw_hb = False
    saw_dispatch = False
    with csv_path.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            mtype = row.get("msg_type", "")
            if mtype == "WORKER_JOIN":
                picked.append(row)
            elif mtype == "HEARTBEAT" and not saw_hb:
                picked.append(row)
                saw_hb = True
            elif mtype == "TASK_DISPATCH" and not saw_dispatch:
                picked.append(row)
                saw_dispatch = True
            if saw_hb and saw_dispatch and any(r.get("msg_type") == "WORKER_JOIN" for r in picked):
                break
    return picked


def extract_pcap_excerpt(pcap_path: Path, udp_port: int | None = None) -> list[dict]:
    """Minimal stdlib-only libpcap reader for Ethernet/Linux SLL IPv4 UDP FleetGuard packets."""
    raw = pcap_path.read_bytes()
    if len(raw) < 24:
        raise ValueError("File too small to be a libpcap capture")
    magic = raw[:4]
    endian = "<" if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1") else ">"
    _, _, _, _, _, _, linktype = struct.unpack(endian + "IHHiIII", raw[:24])
    offset = 24
    events = []
    saw_hb = False
    saw_dispatch = False
    while offset + 16 <= len(raw):
        ts_sec, ts_usec, incl_len, _ = struct.unpack(endian + "IIII", raw[offset:offset + 16])
        offset += 16
        frame = raw[offset:offset + incl_len]
        offset += incl_len
        if linktype == 1 and len(frame) >= 14:        # Ethernet
            l3 = frame[14:]
        elif linktype == 113 and len(frame) >= 16:    # Linux cooked capture (SLL)
            l3 = frame[16:]
        elif linktype == 101:                         # Raw IPv4
            l3 = frame
        else:
            continue
        if len(l3) < 28 or (l3[0] >> 4) != 4 or l3[9] != 17:  # IPv4 + UDP
            continue
        ihl = (l3[0] & 0x0F) * 4
        sport, dport, udp_len, _ = struct.unpack("!HHHH", l3[ihl:ihl + 8])
        if udp_port is not None and udp_port not in (sport, dport):
            continue
        payload = l3[ihl + 8:ihl + udp_len]
        pkt = try_decode(payload)
        if pkt is None:
            continue
        name = pkt.message_type.name
        keep = False
        if name in ("WORKER_JOIN", "JOIN_ACK"):
            keep = True
        elif name == "HEARTBEAT" and not saw_hb:
            keep = True
            saw_hb = True
        elif name == "TASK_DISPATCH" and not saw_dispatch:
            keep = True
            saw_dispatch = True
        if keep:
            events.append({
                "timestamp": f"{ts_sec}.{ts_usec:06d}",
                "sport": sport,
                "dport": dport,
                "msg_type": name,
                "worker_id": pkt.worker_id,
                "task_id": pkt.task_id,
                "attempt": pkt.attempt,
                "size_bytes": len(payload),
            })
        if saw_hb and saw_dispatch and any(e["msg_type"] == "WORKER_JOIN" for e in events):
            break
    return events


def prove_join_before_hub(output_dir: Path, lead_seconds: float = 2.4, tasks: int = 5) -> int:
    logs = output_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    port = allocate_udp_port()
    worker_log = logs / "worker_1.jsonl"
    worker_console = (logs / "worker_1_console.txt").open("w", encoding="utf-8")
    server_console = (logs / "server_console.txt").open("w", encoding="utf-8")
    worker_proc = None
    server_proc = None
    try:
        # Step 1: start Worker 1 BEFORE the hub exists.
        worker_proc = subprocess.Popen(
            [sys.executable, str(SRC / "worker.py"), "--id", "1",
             "--port", str(port), "--log", str(worker_log)],
            cwd=ROOT, stdout=worker_console, stderr=subprocess.STDOUT,
        )
        time.sleep(lead_seconds)

        # Step 2: start the hub after Worker 1 has retried WORKER_JOIN.
        server_proc = subprocess.Popen(
            [sys.executable, str(SRC / "server.py"), "--port", str(port),
             "--tasks", str(tasks), "--min-workers", "1", "--output", str(output_dir)],
            cwd=ROOT, stdout=server_console, stderr=subprocess.STDOUT,
        )
        code = server_proc.wait(timeout=15)
        if code != 0:
            raise RuntimeError(f"Hub exited with code {code}; see {output_dir / 'logs' / 'server_console.txt'}")
    finally:
        for proc in (worker_proc, server_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
        for proc in (worker_proc, server_proc):
            if proc is not None:
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        worker_console.close()
        server_console.close()

    # Inspect evidence from worker_1.jsonl and server.jsonl.
    w_joins = []
    with worker_log.open(encoding="utf-8") as stream:
        for line in stream:
            rec = json.loads(line)
            if rec.get("event") == "packet_send" and rec.get("message_type") == "WORKER_JOIN":
                w_joins.append(rec)

    s_registered = []
    s_first_dispatch = None
    with (logs / "server.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            rec = json.loads(line)
            if rec.get("event") == "worker_registered":
                s_registered.append(rec)
            elif rec.get("event") == "dispatch" and s_first_dispatch is None:
                s_first_dispatch = rec

    print("=== Khaled Join-Before-Hub Proof ===")
    print(f"Worker 1 WORKER_JOIN packets sent: {len(w_joins)}")
    for j in w_joins:
        print(f"  {j['timestamp_utc']}  worker_id={j['worker_id']}  note={j.get('note', '')!r}")
    print(f"Hub worker_registered events: {len(s_registered)}")
    for r in s_registered:
        print(f"  {r['timestamp_utc']}  worker_id={r['worker_id']}  addr={r['address']}  credit={r['credit']}")
    if s_first_dispatch:
        print(f"First TASK_DISPATCH: {s_first_dispatch['timestamp_utc']}  "
              f"task_id={s_first_dispatch['task_id']}  worker_id={s_first_dispatch['worker_id']}  "
              f"attempt={s_first_dispatch['attempt']}")
    summary = json.loads((output_dir / "metrics" / "summary.json").read_text(encoding="utf-8"))
    print(f"Summary: status={summary['status']} completed={summary['completed_tasks']}/{tasks} "
          f"worker_idle_time_ms={summary['worker_idle_time_ms']}")

    passed = len(w_joins) >= 2 and len(s_registered) >= 1 and summary["status"] == "PASS"
    print("RESULT:", "PASS" if passed else "FAIL")
    return 0 if passed else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "khaled_join_proof")
    parser.add_argument("--lead", type=float, default=2.4, help="seconds to run worker before hub")
    parser.add_argument("--tasks", type=int, default=5)
    parser.add_argument("--csv", type=Path, default=None, help="extract excerpt from server_packets.csv")
    parser.add_argument("--pcap", type=Path, default=None, help="extract excerpt from capture.pcap")
    parser.add_argument("--port", type=int, default=5000, help="UDP port filter for --pcap")
    args = parser.parse_args()

    if args.csv is not None:
        rows = extract_csv_excerpt(args.csv)
        for row in rows:
            print(row)
        return 0
    if args.pcap is not None:
        for ev in extract_pcap_excerpt(args.pcap, udp_port=args.port):
            print(ev)
        return 0
    return prove_join_before_hub(args.out.resolve(), lead_seconds=args.lead, tasks=args.tasks)


if __name__ == "__main__":
    raise SystemExit(main())
