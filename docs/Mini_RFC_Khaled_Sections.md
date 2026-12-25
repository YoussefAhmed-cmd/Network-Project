# FleetGuard-RJDAP v1 — Mini-RFC Contribution (Khaled)

**Assigned Sections:** 4.1 Registration, 4.2 Heartbeats, 4.3 Dispatch and flow control, 4.7 Shutdown, 5.5 Performance, and 6.1 Setup  
**Protocol Version:** FleetGuard-RJDAP v1 (16-byte fixed UDP header `!2sBBIHHI`, max datagram 512 B)  
**Author:** Khaled (Team 31 — CSE361 Fall 2026, Project 2)

> **Implementation note:** The repository (`src/protocol.py`, `src/server.py`, `src/worker.py`) builds on the Phase 1 prototype rather than a separate `Team31_Phase2` snapshot. Specific differences from the planning sheet (e.g., `credit` domain, `MAX_JOBS_IN_FLIGHT`, `worker_timeout`, and explicit `JOIN_ACK`) are documented alongside each section below.

---

## 4.1 Registration

A compute node enters a FleetGuard-RJDAP run by sending a `WORKER_JOIN` datagram (`MsgType.WORKER_JOIN = 1`) carrying:
- `worker_id` (16-bit unsigned integer, valid range `1..65535`),
- `task_id = 0`, `attempt = 0`,
- 1-byte **Ready Credit** payload (`!B`, packed via `pack_credit()` in `src/protocol.py`).

### 4.1.1 Worker Startup and Join Retry

Because UDP offers no delivery guarantee, a worker **may start before the Command Hub is listening**. In `Worker.run()` (`src/worker.py`):
1. Immediately on startup, the worker sends `WORKER_JOIN` with `credit = 1`.
2. Until the worker receives its first `TASK_DISPATCH` (`self.has_received_task == False`), it retransmits `WORKER_JOIN` every `1.0 s` (`note="join_retry"`).
3. Once a `TASK_DISPATCH` arrives, `has_received_task` becomes `True` and join retries stop; periodic `HEARTBEAT` frames maintain liveness thereafter.

### 4.1.2 Hub Registration Handling

In `Dispatcher.receive()` (`src/server.py`):
- On `WORKER_JOIN`, the hub validates `1 <= worker_id <= 65535` and parses the 1-byte credit payload via `unpack_credit()`.
- If `worker_id` is unseen **or** arrives from a new `(ip, port)` address, the hub creates a fresh `WorkerInfo(addr, now, credit)` entry and adds `worker_id` to `self.seen_worker_ids`.
- If `worker_id` is already registered at the same address, the hub **preserves** its existing smoothed `turnaround`/`deviation` lease estimate, updates `credit`, and calls `heard_from(worker_id, now)` to clear any probation/dead flag.
- Each registration emits a `worker_registered` event in `logs/server.jsonl`.
- **Current repo difference:** No separate `JOIN_ACK` message type is defined in `MsgType` (`1..5`); the worker infers successful registration from receiving its first `TASK_DISPATCH`.

### 4.1.3 Measured Join-Before-Hub Proof (`tests/prove_khaled_join.py`)

Starting Worker 1 approximately `2.4 s` before the hub produced:

```text
Worker 1 WORKER_JOIN packets sent: 4
  2026-12-25T14:11:10.972+00:00  worker_id=1  note=''
  2026-12-25T14:11:11.999+00:00  worker_id=1  note='join_retry'
  2026-12-25T14:11:13.025+00:00  worker_id=1  note='join_retry'
  2026-12-25T14:11:14.062+00:00  worker_id=1  note='join_retry'
Hub worker_registered events: 1
  2026-12-25T14:11:14.067+00:00  worker_id=1  addr=127.0.0.1:58592  credit=1
First TASK_DISPATCH: 2026-12-25T14:11:14.070+00:00  task_id=1  worker_id=1  attempt=1
Summary: status=PASS completed=5/5 worker_idle_time_ms=8.731
```

---

## 4.2 Heartbeats

Workers emit `HEARTBEAT` (`MsgType.HEARTBEAT = 2`) datagrams every `heartbeat_interval` (default `0.3 s` in `src/worker.py`) carrying their current 1-byte Ready Credit payload (`pack_credit(1)`).

### 4.2.1 Hub Processing and Liveness Recovery

In `Dispatcher.receive()` (`src/server.py`):
- A `HEARTBEAT` **never creates a new registration**. If `worker_id` is not in `self.workers`, the packet is ignored.
- For a known worker, the hub updates `known.credit = credit` and calls `heard_from(worker_id, now)`, which refreshes `last_seen = now` and clears `on_probation` or `dead` (logging `worker_back`).
- Existing `turnaround` and `deviation` lease estimates are preserved across heartbeats.

### 4.2.2 Silence Thresholds

- **Worker-side heartbeat interval:** `0.3 s` (`300 ms`), sent inside the worker's main loop between non-blocking/short-timeout receives and single-job `compute_next()` steps so heartbeats keep flowing while jobs are queued.
- **Hub-side dead-worker timeout:** `worker_timeout = 1.0 s` (`1000 ms`) by default (`--worker-timeout` CLI flag). In the planning design, a `500 ms` silence threshold stops new dispatches earlier while `1.0 s` declares the worker dead; in the current code, `on_probation` (set on lease expiration, initial `0.5 s`) plays the role of pausing dispatches until a valid packet (`HEARTBEAT` or `TASK_RESULT`) proves liveness, and `worker_timeout = 1.0 s` declares the worker `dead`.

---

## 4.3 Dispatch and Flow Control

Flow control in FleetGuard-RJDAP is **receiver-driven** via **Ready Credit**: each worker advertises how many new jobs it can accept in every `WORKER_JOIN` and `HEARTBEAT` packet.

### 4.3.1 Eligibility (`eligible_workers`)

A worker is eligible to receive a `TASK_DISPATCH` in `Dispatcher.eligible_workers()` if and only if **all three** conditions hold:
1. `worker.credit > 0` (the worker advertised available capacity),
2. `not worker.on_probation` (no unrecovered lease expiration),
3. `not worker.dead` (not silent beyond `worker_timeout`).

### 4.3.2 Worker Selection and Priority (`select_worker`, `dispatch_next`)

- **Reassignments first:** If `self.put_back_queue` is non-empty, `dispatch_next()` picks the oldest returned job before issuing any new `next_task_id`.
- **Exclusion on retry:** `select_worker(now, exclude=job.worker_id)` prefers any eligible worker other than the previous assignee, falling back to the full eligible pool only if no alternative exists.
- **Round-robin fairness:** Within the candidate list (`sorted(self.workers)` filtered by eligibility), selection rotates deterministically via `self.round_robin_index % len(choices)`.

### 4.3.3 Ready Credit and Concurrency Limit

- In the **current codebase**, `pack_credit()` / `unpack_credit()` accept `{0, 1}` and `MAX_JOBS_IN_FLIGHT = 1` keeps dispatch sequential across the hub (so at most one job is leased at a time). Note that `tests/test_lease.py` already exercises multi-job reassignment by patching `MAX_JOBS_IN_FLIGHT = 4`.
- In the **target Phase 2 design** (described in the team work distribution), Ready Credit generalizes to `0..4` slots per worker to bound per-worker buffering and prevent any fast hub from overwhelming a slow worker under bursts. With `MAX_JOBS_IN_FLIGHT = 1`, three of four workers are necessarily idle during every job's round trip, which directly dominates `worker_idle_time_ms` (Section 5.5).

---

## 4.7 Shutdown

### 4.7.1 Hub Shutdown Sequence

1. The hub exits its main `while len(self.completed) < self.total_tasks` loop either when all `total_tasks` unique results are recorded, when `startup_timeout` (`15 s`) expires before `min_workers` join, or when the overall processing deadline expires (`startup_timeout + max(30, total_tasks * 0.25)`).
2. `Dispatcher.run()` records the final `worker_idle_time_ms` tick and `total_completion_time_s`, then calls `Dispatcher.finish()`.
3. `finish()` runs the late re-ACK grace loop (`finish_grace`, default `0.6 s`) and `endpoint.drain_outbound()` so any delayed or retransmitted `TASK_RESULT` packets receive an `ACK_RESULT` without double-counting.
4. `write_results()` writes `metrics/tasks.csv`, `metrics/summary.json`, and `metrics/summary.csv`, then flushes and closes `server.jsonl` and `server_packets.csv`. Exit code is `0` on `PASS`, `2` on `FAIL`.

### 4.7.2 Worker Shutdown Sequence

Workers run an infinite event loop until terminated by `SIGINT` / `SIGTERM` (`_install_sigterm_handler()` maps `SIGTERM` to `KeyboardInterrupt` so the `finally` block executes cleanly). On exit, each worker logs a `worker_end` summary record (`executions`, `cache_hits`, `retransmissions`, `abandoned_acks`, packet counts, and fragment stats) and closes `worker_<id>.jsonl` and `w<id>_packets.csv`. In `run_experiments.py`, client 1 is killed with `kill()` (no goodbye message) during the `crash` scenario to simulate an abrupt node failure.

---

## 5.5 Performance

### 5.5.1 `worker_idle_time_ms` Definition

`Dispatcher.update_idle_time(now)` in `src/server.py` measures **cumulative eligible-worker idle time** in milliseconds from the moment `min_workers` have joined until all `total_tasks` complete:

$$\text{worker\_idle\_time\_ms} = 1000 \sum_{k} \Delta t_k \cdot \big|\{\, w \in \text{eligible}(t_k) : w \text{ holds no leased job} \,\}\big|$$

### 5.5.2 Measured Baseline Results (`--netem off`, 5 runs × 1,000 tasks)

Executed with `python run_experiments.py --netem off --scenarios baseline --runs 5 --out results/khaled_baseline/raw` on Windows (Python 3.14.2, loopback UDP port 5000, 4 workers, `LARGE_TASK_SIZE = 1203` B = 3 fragments per dispatch):

| Run | Tasks | Completion Time (s) | Reassigned | Duplicates Dropped | Duplicate Execs | `worker_idle_time_ms` | Status |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| 1 | 1000/1000 | 0.6284 | 0 | 0 | 0 | 1104.403 | PASS |
| 2 | 1000/1000 | 0.6409 | 0 | 0 | 0 | 1132.701 | PASS |
| 3 | 1000/1000 | 0.6639 | 0 | 0 | 0 | 1132.264 | PASS |
| 4 | 1000/1000 | 0.6645 | 0 | 0 | 0 | 1143.658 | PASS |
| 5 | 1000/1000 | 0.6831 | 0 | 0 | 0 | 1272.679 | PASS |

**Aggregate `worker_idle_time_ms` (Baseline, 5 runs):** `min = 1104.403 ms`, `median = 1132.701 ms`, `max = 1272.679 ms`.  
*(Note: run-by-run values in `results/khaled_baseline/runs.csv` should be cited alongside the final Linux VM `results_real/runs.csv` once all 5 real-netem scenarios are run together.)*

### 5.5.3 Why `worker_idle_time_ms` Varies Across Scenarios

- **Sequential baseline (`MAX_JOBS_IN_FLIGHT = 1`):** With 4 eligible workers and only 1 job in flight at a time, 3 workers are always idle. Thus cumulative idle time scales as roughly `3 × active_run_time`. Run-to-run variation (`1104–1273 ms`) comes from OS scheduling jitter on loopback UDP.
- **Worker crash:** After worker 1 dies, only 3 workers remain (2 idle instead of 3), while lease expiration pauses dispatch until reassignment finishes.
- **Severe loss (10%) and Delayed ACKs (150 ms):** Every lost fragment/result or delayed ACK stretches the hub's wait time per task, increasing the total duration during which the other eligible workers sit idle.
- **Reordering (`delay 10ms 10ms`):** Out-of-order fragment delivery adds modest per-task reassembly latency, raising idle time proportionally.

| Scenario | Runs | `worker_idle_time_ms` min / median / max | Notes |
| --- | ---: | --- | --- |
| Baseline (local, no netem) | 5 | `1104.403 / 1132.701 / 1272.679` | Measured via `results/khaled_baseline/` |
| Baseline (Linux VM + pcap) | 5 | _pending real Linux run_ | `results_real/runs.csv` |
| Worker crash | 5 | _pending real Linux run_ | `results_real/runs.csv` |
| Severe loss (10%) | 5 | _pending real Linux run_ | `results_real/runs.csv` |
| Delayed ACKs (150 ms) | 5 | _pending real Linux run_ | `results_real/runs.csv` |
| Reordering (`delay 10ms 10ms`) | 5 | _pending real Linux run_ | `results_real/runs.csv` |

---

## 6.1 Setup

- **Software:** Python 3.10+ (standard library only for the protocol, hub, worker, and pcap excerpt parser); `iproute2` (`tc`) and `tcpdump` on Linux for real netem and `.pcap` captures; `matplotlib` if plotting summaries.
- **Topology:** Single host loopback (`127.0.0.1`, interface `lo`, UDP port `5000` in `run_experiments.py`): 1 Command Hub process (`src/server.py`) and 4 independent Worker processes (`src/worker.py --id 1..4`), each running 1,000 synthetic hash tasks (`LARGE_TASK_SIZE = 1203` B, fragmented into 3 UDP datagrams ≤ 512 B).
- **Run procedure (shared Linux VM):**
  1. Run scenarios one at a time (all share UDP port `5000` and interface `lo`).
  2. Always pass `--out results_real/raw` so real-netem runs do not mix with emulator/local runs.
  3. Baseline command (Khaled):
     ```bash
     sudo python3 run_experiments.py --netem real --scenarios baseline --runs 5 --out results_real/raw
     ```
- **Observed Packet Excerpt (from `results/khaled_baseline/raw/*/logs/server_packets.csv`, Run 1):**

| Time (UTC) | Dir | Message | `Task_ID` | `Worker_ID` | `Att` | Frag | Bytes | CRC32 |
| --- | --- | --- | ---: | ---: | ---: | --- | ---: | --- |
| `14:11:16.793` | recv | `WORKER_JOIN` | 0 | 1 | 0 | — | 17 | `0xa505df1b` |
| `14:11:16.799` | recv | `WORKER_JOIN` | 0 | 2 | 0 | — | 17 | `0xa505df1b` |
| `14:11:16.807` | recv | `WORKER_JOIN` | 0 | 3 | 0 | — | 17 | `0xa505df1b` |
| `14:11:16.816` | recv | `WORKER_JOIN` | 0 | 4 | 0 | — | 17 | `0xa505df1b` |
| `14:11:16.816` | send | `TASK_DISPATCH` | 1 | 1 | 1 | `0/3` | 512 | `0x6c2cd833` |
| `14:11:17.093` | recv | `HEARTBEAT` | 0 | 1 | 0 | — | 17 | `0xa505df1b` |

Once the real Linux VM run finishes, extract the same sequence directly from `capture.pcap` with:
```bash
python3 tests/prove_khaled_join.py --pcap results_real/raw/<baseline_run_dir>/capture.pcap --port 5000
```
