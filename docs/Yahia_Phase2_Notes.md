# Yahia — Phase 2 Checklist, Proof, Linux Netem Commands & Defense Notes .. 

## 1. Strictly Yahia's Code in This Branch
- **`src/worker.py`**: `rto`, `add_rtt`, `send_result`, `wait_for_ack`, `on_task`, `on_ack` (Karn RTT sampling), `resend_unacked` (exponential backoff capped at 6 resends).
- **`src/server.py`**: `UdpEndpoint` integration and the `finish()` late re-ACK grace loop (keeping teammates' Phase 1 code untouched).
- **`src/netlog.py`**: `Impairment` (deterministic seeded loss/delay/jitter emulator) and `UdpEndpoint` (UDP socket wrapper with optional `packet_log` hook for Ahmed Hashem's `PacketLog`).
- **`tests/test_yahia_reliability.py`**: Unit tests strictly for Yahia's core and support functions.
- **`tests/run_delayack_yahia.py`**: Yahia-only Delayed ACKs test (`delay 150ms` hub outbound only), proof verifier, and stdlib `.pcap` excerpt reader.
- **`docs/Mini_RFC_Yahia_Sections.md`**: Mini-RFC Sections `5.2`, `5.4`, and `7`.

---

## 2. Reproducing Yahia's Local Proof
```bash
python tests/test_protocol.py -v
python tests/test_yahia_reliability.py -v
python tests/run_delayack_yahia.py --netem emulator --tasks 20 --out results/delayack_yahia
```
Once Ahmed Hashem merges `PacketLog` (`w1_packets.csv`):
```bash
python tests/run_delayack_yahia.py --prove-csv <path/to/w1_packets.csv>
```

---

## 3. Running Yahia's Real `tc netem` Test + `.pcap` Capture (Linux VM)
After teammates merge their parts (multi-slot Ready Credit, `PacketLog`, `run_experiments.py`):
```bash
# Exact team command for Yahia's Delayed ACKs scenario:
sudo python3 run_experiments.py --netem real --scenarios delayack --runs 5 --out results_real/raw

# Or standalone using Yahia's script:
sudo python3 tests/run_delayack_yahia.py --netem real --tasks 1000 --out results_real/raw/delayack_run01
python3 tests/run_delayack_yahia.py --pcap results_real/raw/delayack_run01/capture.pcap
```

Exact `tc` commands for Hub outbound-only `delay 150ms` (UDP `sport 5000`):
```bash
sudo tc qdisc replace dev lo root handle 1: prio bands 3 priomap 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1
sudo tc qdisc add dev lo parent 1:1 handle 10: netem delay 150ms
sudo tc filter add dev lo protocol ip parent 1:0 prio 1 u32 match ip protocol 17 0xff match ip sport 5000 0xffff flowid 1:1
# Cleanup:
sudo tc qdisc del dev lo root
```

---

## 4. Metric Table Template (`total_completion_time` — Fill After All 5 Team Real-Netem Runs)
Once all teammates finish their real `tc netem` runs into `results_real/runs.csv`, fill in min / median / max of `total_completion_time` across all 5 runs of every scenario:

| Scenario | Netem | Min (s) | Median (s) | Max (s) | Why It Varies |
| --- | --- | --- | --- | --- | --- |
| Baseline | None | _TBD (after team merge)_ | _TBD_ | _TBD_ | OS scheduling & UDP loopback jitter |
| Worker Crash | Kill W1 at 300 | _TBD_ | _TBD_ | _TBD_ | Fixed lease timeout on W1's in-flight jobs + 3-worker tail |
| Severe Loss | `loss 10%` | _TBD_ | _TBD_ | _TBD_ | Random number/location of dropped `TASK_DISPATCH` (500ms lease) vs `TASK_RESULT`/`ACK` (RTO) |
| Delayed ACKs | `delay 150ms` hub outbound | _TBD_ | _TBD_ | _TBD_ | Deterministic outbound delay per cycle + initial RTO calibration wave |

---

## 5. Oral Defense Cheat Sheet (Without Notes)
1. **`RTO = SRTT + max(G, 4 × RTTVAR)`:** `SRTT` tracks smoothed RTT ($\alpha = 1/8$), `RTTVAR` tracks jitter ($\beta = 1/4$), `4 × RTTVAR` leaves a 4-deviation safety margin, and clock granularity `G = 25 ms` stops `RTO` collapsing below OS tick jitter on constant-delay links.
2. **Why resent packets aren't used for RTT (Karn's Algorithm):** Retransmission ambiguity—the worker can't tell whether the arriving `ACK_RESULT` acknowledged the original send or the resend. So `add_rtt()` runs only when `resends == 0`, while `backed_off_rto` persists until a clean ACK arrives.
3. **Why workers stop after 6 resends:** Exponential backoff (`0.1 → 0.2 → 0.4 → 0.8 → 1.6 → 2.0 → 2.0 s` = `7.1 s`) survives $99.99999\%$ of 10%-loss drops while preventing infinite retransmission loops if the Hub exits or crashes.
4. **Why the Hub has a late re-ACK loop in `finish()`:** Final `ACK_RESULT` packets may be delayed or dropped right when the last task finishes; staying open for a grace window lets the Hub re-ACK late retransmissions without double-counting and drain delayed outbound packets.

---

## 6. Peer Review Checklist (Reviewing Ahmed Hashem)
- [ ] Ask him to explain all header fields, sizes, `struct.pack` format, and network byte order (`!`).
- [ ] Verify CRC32 coverage and test flipping 1 bit so `unpack_packet` rejects the packet cleanly.
- [ ] Verify fragmentation math and test out-of-order reassembly (`2, 0, 1`) in `Reassembler`.
- [ ] Verify `PacketLog` writes one CSV line per datagram and plugs into `UdpEndpoint(..., packet_log=...)`.
- [ ] Cross-check his Mini-RFC sections (4.4, 4.8, 6.4, 6.5) against the code.
