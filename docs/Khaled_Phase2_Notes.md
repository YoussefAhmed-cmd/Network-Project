# Khaled — Phase 2 Checklist, Proof, Commands, Defense Notes & Review of Youssef

## 1. Khaled's Code and Artifacts in This Repo
- **`src/server.py`**:
  - `WorkerInfo` (registration state, `credit`, `on_probation`, `dead`, `last_seen`)
  - `eligible_workers`, `select_worker`, `dispatch_next` (Ready Credit + round-robin + retry exclusion)
  - `WORKER_JOIN` and `HEARTBEAT` handling inside `receive()`
  - `update_idle_time()` and numeric `worker_idle_time_ms` output in `write_results()` (replaces the Phase 1 placeholder string)
- **`src/worker.py`**: `WORKER_JOIN` initial send + `1.0 s` retry loop before the first `TASK_DISPATCH`, periodic `HEARTBEAT` sender (`0.3 s`), Ready Credit packing (`pack_credit(1)`).
- **`run_experiments.py`**: includes numeric `worker_idle_time_ms` in console output and `metric_summary.csv` (backwards-compatible with old string rows).
- **`tests/test_khaled_join_heartbeat.py`**: 5 unit tests covering registration, heartbeat refresh/filtering, Ready Credit/probation/dead gating, round-robin + exclusion, `worker_idle_time_ms` accounting, and worker packet encoding.
- **`tests/prove_khaled_join.py`**: live join-before-hub proof runner + `--csv` and stdlib-only `--pcap` excerpt extractors.
- **`docs/Mini_RFC_Khaled_Sections.md`**: Mini-RFC Sections `4.1`, `4.2`, `4.3`, `4.7`, `5.5`, and `6.1`.

---

## 2. Commands Run & Verified (Windows Local)
```powershell
# Unit tests (5/5 OK)
python -m unittest tests/test_khaled_join_heartbeat.py -v

# Live proof: Worker 1 starts 2.4 s BEFORE the hub, retries WORKER_JOIN 4 times, registers & gets Task 1
python tests/prove_khaled_join.py --out results/khaled_join_proof

# 5-run baseline (5/5 PASS, 1000/1000 tasks, 0 duplicate executions)
python run_experiments.py --netem off --scenarios baseline --runs 5 --out results/khaled_baseline/raw

# Extract WORKER_JOIN / TASK_DISPATCH / HEARTBEAT excerpt from server_packets.csv
python tests/prove_khaled_join.py --csv <run_dir>/logs/server_packets.csv
```

---

## 3. Remaining Step on Linux VM (Real `tcpdump` `.pcap` Captures)
Because this machine is Windows without `tc` / `tcpdump` / WSL, run the final baseline batch on the shared Linux VM to capture `.pcap` files for at least 2 runs:
```bash
sudo python3 run_experiments.py --netem real --scenarios baseline --runs 5 --out results_real/raw
python3 tests/prove_khaled_join.py --pcap results_real/raw/<baseline_run_dir>/capture.pcap --port 5000
```

---

## 4. Oral Defense Cheat Sheet (Without Notes)
1. **Ready Credit:** Receiver-driven flow control — each worker tells the hub how many jobs it can still accept (`credit` byte in `WORKER_JOIN` / `HEARTBEAT`). The hub only dispatches to workers with `credit > 0`, not on probation, and not dead.
2. **Limit of 4 jobs per worker (design vs current repo):** The Phase 2 spec caps each worker at 4 in-flight jobs to bound memory and prevent a fast hub from overwhelming a slow worker. The current repo still uses `pack_credit` ∈ `{0, 1}` and `MAX_JOBS_IN_FLIGHT = 1` (sequential dispatch), while `test_lease.py` tests `MAX_JOBS_IN_FLIGHT = 4` via monkey-patching.
3. **Why stop sending after 500 ms of silence (and wait 1 s to declare dead):** Pausing dispatches early (`on_probation` / `500 ms` silence in design) avoids piling new tasks onto a stalled worker, while waiting `worker_timeout = 1.0 s` before declaring it `dead` absorbs brief jitter/GC pauses so a live worker is not falsely killed.
4. **Why Worker retries `WORKER_JOIN`:** UDP is connectionless; a worker started before the hub (or whose first `WORKER_JOIN` is dropped) must keep retrying every `1.0 s` until a `TASK_DISPATCH` confirms it is registered.

---

## 5. Peer Review of Youssef (Lease Timeout & Reassignment)
Reviewed: `src/server.py` (`WorkerInfo.add_sample`, `WorkerInfo.lease_timeout`, `put_back`, `check_timers`, `heard_from`), `src/worker.py` (`compute_next`), `run_experiments.py` (`run_one`), `tests/test_lease.py`, and `docs/Mini_RFC_Youssef_4.6_5.3_6.2.docx`.

- **Strengths:**
  - `lease_timeout()` cleanly combines network + job turnaround (`turnaround`), safety margin (`max(LEASE_MIN_MARGIN, 4 * deviation)`), and resend headroom (`RESEND_ROOM = 0.4 s`), clamped at `LEASE_MAX = 2.0 s`.
  - Probation (`on_probation = True`) and `heard_from()` cleanly prevent piling work onto a worker after a lease timeout while allowing instant recovery on the next valid packet.
  - `put_back()` preserves `job.attempt` and `job.sent_at`, so late results from earlier attempts are still timed accurately against their own dispatch.
  - `run_one()` in `run_experiments.py` cleanly kills client 1 at 30% of results and checks that no reassigned task is accepted by worker 1.
- **Issues found to flag to Youssef:**
  1. **Pre-existing failure in `tests/test_lease.py`:** `test_expired_lease_moves_job_and_starts_probation` asserts `len(self.net.sent) == 1` after one dispatch, which now fails (`AssertionError: 3 != 1`) because Ahmed Hashem's fragmentation sends **3 datagrams** per `1203`-byte job. Update that assertion to count distinct `(task_id, attempt)` dispatches (or fragment count `3`).
  2. **Windows temp-dir cleanup in `tests/test_lease.py`:** `ReassignmentTests.setUp()` registers `self.addCleanup(self.hub.logger.close)` but not `self.addCleanup(self.hub.packet_log.close)`, causing `[WinError 32]` during `TemporaryDirectory` cleanup on Windows.
  3. **Follow-up question for oral review:** Ask Youssef to explain without notes why `RESEND_ROOM = 0.4 s` is included inside `lease_timeout`, and why a `lease_timeout` event puts a worker on probation instead of immediately declaring it `dead`.
