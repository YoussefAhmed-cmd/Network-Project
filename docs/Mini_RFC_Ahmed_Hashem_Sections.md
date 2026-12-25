# FleetGuard-RJDAP v1 — Mini-RFC Contribution (Ahmed Hashem)

**Assigned Sections:** 4.4 Fragmentation, 4.8 Error handling, 6.4 netem commands, and 6.5 Scripts and outputs  
**Protocol Version:** FleetGuard-RJDAP v1 (16-byte fixed UDP header `!2sBBIHHI`, max datagram 512 B)  
**Author:** Ahmed Hashem (Team 31 — CSE361 Fall 2026, Project 2)

> **Header size note:** The repository retains the Phase 1 **16-byte** fixed big-endian header (`!2sBBIHHI`, with a 2-byte ASCII Magic field `"FG"` = `0x4647`) rather than the 15-byte layout mentioned in the planning sheet, keeping all existing modules and tests compatible.

---

## 4.4 Fragmentation

FleetGuard-RJDAP enforces an application-layer datagram cap of `MAX_DATAGRAM_SIZE = 512` bytes to stay well below typical IP/Ethernet MTU limits and avoid IP fragmentation. When a job payload exceeds the space available after the 16-byte common header (`MAX_PAYLOAD_SIZE = 496` bytes), the Command Hub splits the job into multiple `TASK_DISPATCH` UDP datagrams and the worker reassembles them before execution.

### 4.4.1 Fragment Sub-Header Layout

Every `TASK_DISPATCH` payload starts with a 4-byte fragment sub-header packed in network byte order (`FRAG_FORMAT = "!BBH"` in `src/protocol.py`):

| Offset (within payload) | Field | Size | Range / Meaning |
| --- | --- | ---: | --- |
| `0` | `frag_index` | 1 B (`B`) | Zero-based index of this fragment (`0` to `frag_count - 1`) |
| `1` | `frag_count` | 1 B (`B`) | Total fragments in this job (`1` to `255`) |
| `2–3` | `total_job_len` | 2 B (`H`) | Total length of the unfragmented job payload in bytes (`0` to `65535`) |
| `4..` | `frag_data` | 0–492 B | Slice of the job payload bytes |

Because the fragment sub-header sits **inside** the UDP payload (after the 16-byte common header), the header's `Payload_Checksum` (**CRC32**) covers both the 4-byte fragment metadata and the job bytes. Any bit error in `frag_index`, `frag_count`, `total_job_len`, or `frag_data` fails checksum verification and causes the packet to be dropped.

### 4.4.2 Fragment Size Calculation (1,203-Byte Job)

The maximum job data carried per datagram is:

$$\text{FRAG\_DATA\_MAX} = 512 - 16 - 4 = 492\text{ bytes}$$

In Phase 2, `pack_task(task_id, payload_size=LARGE_TASK_SIZE)` generates deterministic `1,203`-byte jobs (the original 12-byte `!III` range/target header followed by deterministic padding). Splitting `1,203` bytes gives $\lceil 1203 / 492 \rceil = 3$ datagrams:

| Fragment | `frag_index / frag_count` | Job Data Bytes | Wire Datagram Size (16 B hdr + 4 B frag hdr + data) |
| --- | :---: | ---: | ---: |
| 1 | `0 / 3` | `492` B | `512` B |
| 2 | `1 / 3` | `492` B | `512` B |
| 3 | `2 / 3` | `219` B | `239` B |
| **Total** | **3 packets** | **1,203 B** | **1,263 B** |

### 4.4.3 Hub Transmission and Worker Reassembly

- **Command Hub (`build_task_packets()` in `src/protocol.py`, `Dispatcher.dispatch()` in `src/server.py`):**
  1. Builds the job bytes via `pack_task(job.task_id, self.task_size)` (default `--task-size 1203`).
  2. Slices the job into chunks of up to `492` bytes, prepends `struct.pack("!BBH", index, count, total_len)`, and wraps each piece with `encode_packet(MsgType.TASK_DISPATCH, task_id, worker_id, attempt, frag_payload)`.
  3. Sends every datagram in order and logs each fragment with note `new frag i/n` or `reassigned frag i/n` in both `server.jsonl` and `server_packets.csv`.
  4. Rejects jobs larger than `65,535` bytes or requiring more than `255` fragments by raising `ProtocolError`.

- **Worker (`read_fragment()` and `Reassembler` in `src/protocol.py`, `Worker.receive()` / `Worker.run()` in `src/worker.py`):**
  - Maintains per-`task_id` partial state containing `count`, `total_len`, `attempt`, `first_seen`, `next_expected`, and a `parts` dict (`index -> bytes`).
  - **Stale and newer attempts:** Fragments carrying a lower `attempt` than the active entry are ignored; a higher `attempt` resets partial state so a reassigned/retried dispatch starts cleanly.
  - **Duplicate suppression:** If `index` is already present in `state["parts"]`, `duplicates` is incremented and the fragment is ignored.
  - **Out-of-order detection:** If `index != state["next_expected"]`, `out_of_order` is incremented (exported as `fragments_out_of_order` in `worker_end`). After inserting `index`, `next_expected` advances across any contiguous received indexes.
  - **Completion check:** Once `len(parts) == count`, fragments `0..count-1` are concatenated in order, the entry is removed from `self.jobs`, the length is verified against `total_len`, and the complete job payload is passed to `Worker.on_task()`.
  - **Expiry:** `Worker.run()` periodically calls `self.reassembler.expire(now)` to discard incomplete jobs older than `timeout = 2.0 s` and increment `expired`, bounding memory when a fragment is permanently lost.

### 4.4.4 Unit-Test Verification (`tests/test_protocol.py`)

Fragmentation and reassembly are verified by unit tests in `tests/test_protocol.py`:
- `test_build_task_packets_1203_bytes`: confirms a 1,203-byte job produces exactly 3 decodable datagrams, each `<= 512` B.
- `test_reassembler_out_of_order`: feeds fragments in order `2, 0, 1` and verifies exact reconstruction with `out_of_order > 0`.
- `test_reassembler_duplicate_fragment`: delivers fragment `0` twice, verifies `duplicates == 1`, and confirms exact reconstruction.
- `test_reassembler_missing_fragment_expires`: delivers only 2 of 3 fragments at `t = 0.0`, calls `expire(2.5)`, and confirms removal with `expired == 1`.
- `test_large_task_pack_and_solve`: packs a 1,203-byte task, fragments it, reassembles out of order (`2, 0, 1`), and checks `solve_task()` matches `expected_result()`.
- `test_small_job_single_fragment`: confirms a 12-byte task travels as a single fragment with `out_of_order == 0`.

---

## 4.8 Error handling

FleetGuard-RJDAP isolates malformed, corrupted, stale, or mismatched datagrams at each layer so bad packets never corrupt hub accounting or crash either process.

### 4.8.1 Wire-Level Validation (`decode_packet` / `try_decode` in `src/protocol.py`)

Every incoming UDP datagram is parsed before any application state is touched. `decode_packet()` raises `ProtocolError` on failure; `try_decode()` wraps it and returns `None` (verified by `test_try_decode_returns_none_on_corruption`, which flips one byte of a valid datagram and checks that `try_decode()` returns `None`).

| Check | Condition Rejected | Outcome |
| --- | --- | --- |
| Datagram length | `< 16` B or `> 512` B | Dropped (`Invalid datagram length`) |
| Magic bytes | `magic != b"FG"` (`0x4647`) | Dropped (`Incorrect magic bytes`) |
| Protocol version | `version != 1` | Dropped (`Unsupported protocol version`) |
| Message type | Not in `MsgType` enum (`1..5`) | Dropped (`Unknown message type`) |
| Payload CRC32 | `zlib.crc32(payload) & 0xFFFFFFFF != header_crc` | Dropped (`CRC32 payload mismatch`) |

> **Scope of CRC32:** `Payload_Checksum` detects accidental bit corruption in the payload (including the 4-byte fragment header on `TASK_DISPATCH`). It does **not** cover the 16-byte common header itself and is not cryptographic integrity or authentication.

### 4.8.2 Fragment-Level Validation (`read_fragment` / `Reassembler.add`)

| Check | Condition Rejected | Outcome |
| --- | --- | --- |
| Fragment header length | `len(payload) < 4` B | Raises `ProtocolError`, logged as `invalid_fragment` |
| Invalid index/count | `count == 0` or `index >= count` | Raises `ProtocolError`, logged as `invalid_fragment` |
| Header mismatch | Same `task_id` and `attempt`, different `count` or `total_len` | Raises `ProtocolError`, logged as `invalid_fragment` |
| Reassembled length | Joined bytes length `!= total_len` | Raises `ProtocolError`, logged as `invalid_fragment` |
| Incomplete job timeout | Missing fragment after `2.0 s` | Dropped by `expire(now)`, increments `expired_fragments` |

### 4.8.3 Session and Application Validation

- **Invalid `Worker_ID`:** Hub ignores packets outside `1..65535`. Workers ignore packets whose `worker_id` does not match their own ID or whose source address differs from `self.server_address`.
- **Unregistered worker / address mismatch:** Non-`JOIN` packets from unknown worker IDs or mismatched `(ip, port)` tuples are logged as `ignored_packet` and discarded.
- **Invalid Ready Credit:** `unpack_credit()` rejects any payload whose length is not 1 byte or whose value is not in `{0, 1}`.
- **Invalid or unexpected `TASK_RESULT`:** Hub verifies `1 <= task_id <= total_tasks`, checks `packet.payload == expected_result(task_id)`, and rejects results for tasks that were never dispatched (`ignored_result`).
- **Mismatched `ReceiptTag` on `ACK_RESULT`:** Worker recomputes `CRC32(Task_ID || cached_result)` and discards any ACK whose tag disagrees (`wrong_receipt_tag`), keeping the task in `self.pending` for retry.

### 4.8.4 Transport / OS Error Handling (`UdpEndpoint` in `src/netlog.py`)

- **`sendto()` errors:** Wrapped in `try`/`except OSError` because UDP treats unreachable peers (e.g., a crashed worker) as best-effort sends.
- **`recvfrom()` errors:** Catches `(ConnectionResetError, OSError)` so Windows' ICMP Port Unreachable error (`WinError 10054`) after a worker is killed does not terminate the Command Hub.

### 4.8.5 Observability and Logging

Dropped and rejected events are recorded in the JSONL logs (`invalid_packet`, `invalid_fragment`, `ignored_packet`, `ignored_result`, `wrong_receipt_tag`) with timestamps, peer addresses, and reasons. The hub also exports `invalid_packets_dropped` in `metrics/summary.json` and `metrics/summary.csv`.

---

## 6.4 netem commands

All authoritative Phase 2 impairment tests use Linux traffic control (`tc` + `netem`, package `iproute2`) on the loopback interface `lo` with UDP port `5000`. Deterministic seeds (`seed <N>`) are passed to every randomized impairment so runs can be reproduced.

### 6.4.1 Exact Linux `tc` Commands (generated by `run_experiments.py`)

Replace `<SEED>` with the run seed (default `run 1` uses `1`, `run N` uses `seed + N - 1`):

| Scenario | Impairment | Exact `tc` Command(s) |
| --- | --- | --- |
| `baseline` | None | *(none — `# no netem in this scenario`)* |
| `crash` | None (kill Client 1 at 30% / 300 tasks) | *(none — `# no netem in this scenario`)* |
| `loss10` | 10% packet loss | `sudo tc qdisc add dev lo root netem loss 10% seed <SEED>` |
| `delayack` | 150 ms delay on hub outbound only | See 3-command block below |
| `reorder` *(extra test)* | 10 ms ± 10 ms jitter (induces packet reordering) | `sudo tc qdisc add dev lo root netem delay 10ms 10ms seed <SEED>` |

**Delayed ACKs (`delayack`, hub outbound only on UDP sport `5000`):**

```bash
sudo tc qdisc add dev lo root handle 1: prio bands 4
sudo tc qdisc add dev lo parent 1:4 handle 40: netem delay 150ms
sudo tc filter add dev lo parent 1: protocol ip u32 match ip protocol 17 0xff match ip sport 5000 0xffff flowid 1:4
```

Band 4 is outside the default `prio` map, so only UDP datagrams sourced from the Command Hub's port (`5000`) traverse the `150 ms` `netem` delay queue; worker-to-hub traffic stays unimpaired.

### 6.4.2 Cleanup and Safety

`run_experiments.py` saves the exact commands executed for each trial to `<run_dir>/commands.txt` and always removes the qdisc in a `finally` block:

```bash
sudo tc qdisc del dev lo root
```

If a run is forcibly interrupted before cleanup finishes, run the command above manually before starting another experiment.

### 6.4.3 Cross-Platform Development Alternatives

- **Built-in Python emulator (`netlog.Impairment`):** Both `src/server.py` and `src/worker.py` accept `--loss`, `--delay-ms`, `--jitter-ms`, and `--seed` for repeatable software-emulated testing on Windows or Linux without root privileges.
- **Windows:** [Clumsy](https://jagt.github.io/clumsy/) can inject loss/delay/reordering manually during debugging, while final reproducible `tc` runs should be executed on a Linux VM or WSL2 kernel with `netem` support.

---

## 6.5 Scripts and outputs

### 6.5.1 Repository Scripts

| Script | Purpose | Key Options / Usage |
| --- | --- | --- |
| `run_experiments.py` | Main Phase 2 runner (1 hub, 4 workers, optional `tc netem`, crash injection, `tcpdump` `.pcap`, CSV summaries) | `--scenarios`, `--runs`, `--tasks`, `--seed`, `--netem {real,off}`, `--interface`, `--out` |
| `tests/run_baseline.py` | Local 4-worker baseline runner (5 × 1,000 tasks, no `netem`, checks `0` duplicate executions) | `--runs`, `--tasks`, `--timeout`, `--output` |
| `run_baseline.sh` / `run_baseline.bat` | Cross-platform wrappers around `tests/run_baseline.py` | `./run_baseline.sh` or `run_baseline.bat` |
| `tests/run_delayack_yahia.py` | Standalone Delayed ACKs runner + JSONL/CSV/PCAP proof extractor | `--netem {emulator,real}`, `--prove-jsonl`, `--prove-csv`, `--pcap` |
| `tests/test_protocol.py` | Unit tests for header, CRC32, `try_decode`, fragmentation, `Reassembler`, and `PacketLog` | `python tests/test_protocol.py -v` |
| `tests/prove_khaled_join.py` | Starts Worker 1 before the hub to prove `WORKER_JOIN` retry and registration | `python tests/prove_khaled_join.py` |
| `analyze_duplicate_evidence.py` | Scans `server_packets.csv` files for tasks with ≥ 2 received `TASK_RESULT` rows | `python analyze_duplicate_evidence.py <run_root>` |
| `extract_pcap_excerpts.py` | Extracts decoded wire-level `.pcap` tables for all 5 scenarios into `results_real/evidence/pcap_excerpts.md` | `--raw`, `--out` |
| `plot_results.py` | Generates `results_real/metric_summary_all.csv` and 4 PNG charts in `results_real/plots/` (stdlib + Pillow) | `--runs-csv`, `--summary-out`, `--plots-dir` |

**Running the Phase 2 `reorder` test on Linux (5 runs × 1,000 tasks, with `.pcap`):**

```bash
sudo python3 run_experiments.py --netem real --scenarios reorder --runs 5 --out results_real/raw
```

Run each scenario (`baseline`, `crash`, `loss10`, `delayack`, `reorder`) separately one at a time, since all scenarios share UDP port `5000` and interface `lo`. Always pass `--out results_real/raw` so real `netem` runs stay separated from emulator tests.

### 6.5.2 Output Directory Structure

```text
results_real/
├── runs.csv                                # one appended summary row per run
├── metric_summary.csv                      # min / median / max statistics for the invocation
└── raw/
    └── <UTC>_<scenario>_seed<N>/
        ├── commands.txt                    # exact tc commands used (or "# no netem...")
        ├── capture.pcap                    # tcpdump capture of UDP port 5000 (when root + tcpdump)
        ├── logs/
        │   ├── server.jsonl                # hub events and packet records (JSONL)
        │   ├── server_packets.csv          # hub per-datagram CSV (PacketLog)
        │   ├── server_console.txt          # hub stdout/stderr
        │   ├── worker_1..4.jsonl           # worker events, RTO updates, fragment counters
        │   ├── w1..w4_packets.csv          # worker per-datagram CSV (PacketLog)
        │   └── worker_1..4_console.txt     # worker stdout/stderr
        └── metrics/
            ├── summary.json                # run-level totals and acceptance metrics
            ├── summary.csv                 # single-row CSV version of summary.json
            └── tasks.csv                   # one row per accepted task
```

### 6.5.3 `PacketLog` CSV Schema (`src/netlog.py`)

`PacketLog` writes one line-buffered, immediately flushed CSV row for every sent and received datagram so packet traces survive abrupt worker termination (`SIGKILL`):

| Column | Example | Description |
| --- | --- | --- |
| `time` | `2026-12-17T14:06:07.413+00:00` | UTC ISO-8601 timestamp (millisecond precision) |
| `monotonic_s` | `330397.605005` | Monotonic clock reading in seconds |
| `direction` | `send` / `recv` | Direction relative to the logging process |
| `msg_type` | `TASK_DISPATCH` | `MsgType` name |
| `task_id` | `1` | Task ID (`0` for `WORKER_JOIN` / `HEARTBEAT`) |
| `worker_id` | `1` | Worker ID |
| `attempt` | `1` | Dispatch attempt number |
| `frag_index` | `0` | Fragment index for `TASK_DISPATCH` (blank otherwise) |
| `frag_count` | `3` | Total fragments for `TASK_DISPATCH` (blank otherwise) |
| `bytes` | `512` | Total UDP application datagram length |
| `crc32` | `0x6c2cd833` | Hex payload CRC32 from the common header |
| `peer` | `127.0.0.1:65525` | Remote `ip:port` |
| `note` | `new frag 0/3` | Optional context (e.g., `computed`, `retransmission 1`, `late_reack`) |

### 6.5.4 `fragments_out_of_order` Reporting & `.pcap` Evidence

After executing all five real-`netem` scenarios (`5` runs × `1,000` tasks each, seeds `1..5`, `4` workers) on Linux (`lo`, UDP port `5000`), the summed `fragments_out_of_order` values across `worker_1..4.jsonl` (`worker_end` event) are:

| Scenario | Runs | `fragments_out_of_order` min / median / max | Notes |
| --- | ---: | :---: | --- |
| `baseline` | 5 | `0 / 0 / 0` | Loopback without jitter; FIFO order preserved |
| `crash` | 5 | `0 / 0 / 0` | No jitter; worker crash triggers lease timeout and reassignment only |
| `loss10` | 5 | `318 / 360 / 378` | When fragment `0/3` is dropped by `loss 10%`, arriving fragments `1/3` and `2/3` have `index != next_expected`, incrementing `fragments_out_of_order` |
| `delayack` | 5 | `0 / 0 / 0` | Constant `150 ms` outbound delay preserves FIFO order |
| `reorder` (`delay 10ms 10ms`) | 5 | `1138 / 1187 / 1193` | Jitter actively reorders 3-fragment dispatches; all 1,000 tasks reassemble and complete cleanly |

**Full Phase 2 metrics summary (`min / median / max` across 5 clean runs per scenario — source: `results_real/metric_summary_all.csv`, charts in `results_real/plots/`):**

| Scenario | `total_completion_time_s` | `reassigned_task_count` | `duplicate_results_dropped` | `worker_idle_time_ms` |
| --- | :---: | :---: | :---: | :---: |
| `baseline` | `0.9259 / 0.9473 / 0.9654` | `0 / 0 / 0` | `0 / 0 / 0` | `2347.376 / 2544.959 / 2636.18` |
| `crash` | `1.3019 / 1.3694 / 1.4329` | `1 / 1 / 1` | `0 / 0 / 0` | `3160.578 / 3379.594 / 3572.027` |
| `reorder` | `27.1087 / 27.3828 / 28.2968` | `0 / 0 / 0` | `0 / 0 / 1` | `85851.312 / 86787.876 / 89781.721` |
| `delayack` | `152.4391 / 152.8508 / 153.215` | `0 / 0 / 0` | `4 / 4 / 7` | `461190.641 / 462449.449 / 463447.865` |
| `loss10` | `180.9053 / 199.0748 / 216.2843` | `254 / 270 / 306` | `119 / 122 / 135` | `478855.273 / 526970.762 / 574835.198` |

**Verified `.pcap` evidence (`reorder`):** all **5** `reorder` runs retain `capture.pcap` in `results_real/raw/`. Below is the decoded excerpt from `results_real/raw/20261225T162433Z_reorder_seed1/capture.pcap` (**Task 1**, frames 5–9; full excerpts for all 5 scenarios are in `results_real/evidence/pcap_excerpts.md`), showing fragments `0/3`, `2/3`, `1/3` arriving out of order, reassembling cleanly, and receiving `ACK_RESULT`:

| Frame | Time (UTC) | +ms | Src → Dst | MsgType | Task | Worker | Att | Frag | Bytes |
| ---: | --- | ---: | --- | --- | ---: | ---: | ---: | :---: | ---: |
| 5 | `16:24:34.822` | 0.00 | `127.0.0.1:5000 → 127.0.0.1:42331` | `TASK_DISPATCH` | 1 | 1 | 1 | 0/3 | 512 |
| 6 | `16:24:34.826` | 4.03 | `127.0.0.1:5000 → 127.0.0.1:42331` | `TASK_DISPATCH` | 1 | 1 | 1 | 2/3 | 239 |
| 7 | `16:24:34.828` | 5.81 | `127.0.0.1:5000 → 127.0.0.1:42331` | `TASK_DISPATCH` | 1 | 1 | 1 | 1/3 | 512 |
| 8 | `16:24:34.839` | 16.56 | `127.0.0.1:42331 → 127.0.0.1:5000` | `TASK_RESULT` | 1 | 1 | 1 | — | 21 |
| 9 | `16:24:34.844` | 22.33 | `127.0.0.1:5000 → 127.0.0.1:42331` | `ACK_RESULT` | 1 | 1 | 1 | — | 20 |
