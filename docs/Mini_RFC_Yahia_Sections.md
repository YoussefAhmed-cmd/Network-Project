# FleetGuard-RJDAP v1 — Mini-RFC Contribution (Yahia)

**Assigned Sections:** 5.2 Node Retransmission, 5.4 Duplicate Suppression at the Node, and 7 Example Use Case Walkthrough  
**Protocol Version:** FleetGuard-RJDAP v1 (16-byte fixed UDP header `!2sBBIHHI`, max datagram 512 B)  
**Author:** Yahia (Team 31 — CSE361 Fall 2026, Project 2)

---

## 5.2 Node Retransmission

Because UDP provides neither delivery guarantees nor congestion/RTT feedback, a compute node (worker) MUST retain each unacknowledged `TASK_RESULT` in its `pending` table until a valid `ACK_RESULT` carrying the matching `ReceiptTag` arrives, or until the bounded retransmission cap is reached.

### 5.2.1 Adaptive RTO Estimation (Jacobson/Karels, RFC 6298)

Each worker maintains two floating-point estimators—smoothed round-trip time (`SRTT`) and round-trip time variation (`RTTVAR`)—initialized lazily on the first unambiguous RTT sample $R$ measured between sending `TASK_RESULT` (`first_sent`) and receiving the matching `ACK_RESULT`:

- **Before the first valid sample:**

$$\text{RTO} = \text{INITIAL\_RTO} = 100\text{ ms}$$

- **On the first valid RTT sample $R$ (`add_rtt`):**

$$\text{SRTT} \leftarrow R, \qquad \text{RTTVAR} \leftarrow \frac{R}{2}$$

- **On each subsequent valid RTT sample $R$ ($\alpha = \frac{1}{8} = 0.125$, $\beta = \frac{1}{4} = 0.25$):**

$$\text{RTTVAR} \leftarrow (1 - \beta)\,\text{RTTVAR} + \beta\,|\text{SRTT} - R|$$

$$\text{SRTT} \leftarrow (1 - \alpha)\,\text{SRTT} + \alpha\,R$$

- **Retransmission Timeout Calculation (`rto`):**

$$\text{RTO} = \text{clamp}\!\Big(\text{SRTT} + \max(G,\; 4 \times \text{RTTVAR}),\; \text{MIN\_RTO},\; \text{MAX\_RTO}\Big)$$

| Parameter | Value | Purpose |
| --- | --- | --- |
| $\alpha$ | `0.125` ($1/8$) | EWMA smoothing weight for `SRTT` |
| $\beta$ | `0.25` ($1/4$) | EWMA smoothing weight for `RTTVAR` |
| $G$ (`CLOCK_GRANULARITY`) | `25 ms` | RFC 6298 clock-granularity guard preventing spurious timeouts when constant delay drives `RTTVAR -> 0` below OS timer tick jitter |
| `INITIAL_RTO` | `100 ms` | Fast LAN recovery while demonstrating RTO adaptation under 150 ms delayed ACKs |
| `MIN_RTO` | `50 ms` | Lower bound preventing retransmission storms on loopback |
| `MAX_RTO` | `2000 ms` | Upper bound capping exponential backoff |
| `MAX_RESENDS` | `6` | Hard retransmission ceiling per unacknowledged `Task_ID` |

### 5.2.2 Karn's Algorithm (Retransmission Ambiguity Avoidance)

When a worker retransmits a `TASK_RESULT` (`resends > 0`) and an `ACK_RESULT` later arrives for that `Task_ID`, the worker **cannot determine** whether the Hub generated that ACK in response to the original transmission or the retransmission. Measuring from `first_sent` overestimates RTT if the original was lost; measuring from `last_sent` underestimates RTT if the original was merely delayed.

FleetGuard-RJDAP enforces both halves of Karn's Algorithm (`on_ack` and `resend_unacked` in `src/worker.py`):

1. **No RTT update on retransmitted results:** `add_rtt()` is called **only** when `entry.resends == 0`.
2. **Backoff persistence (`backed_off_rto`):** When any pending result times out and doubles its timeout, the worker records `backed_off_rto` and uses $\max(\text{RTO},\; \text{backed\_off\_rto})$ for newly dispatched tasks until an unambiguous (`resends == 0`) ACK arrives, at which point `add_rtt()` initializes/updates `SRTT` and clears `backed_off_rto`.

### 5.2.3 Exponential Backoff and the 6-Resend Cap

On each timeout in `resend_unacked()`, the worker:

1. Checks whether `entry.resends >= MAX_RESENDS` (`6`). If so, it removes `task_id` from `pending`, logs `max_resends_reached`, and increments `abandoned_acks`.
2. Otherwise, it increments `entry.resends`, doubles `entry.timeout = min(MAX_RTO, entry.timeout * 2.0)`, updates `backed_off_rto`, and retransmits the cached `TASK_RESULT` logged with note `retransmission <N>`.

**Why workers stop after 6 resends:**
- Under 10% packet loss, the probability that 7 consecutive transmissions (1 initial + 6 resends) all fail is $0.10^7 = 10^{-7}$.
- Worst-case retry duration from `INITIAL_RTO = 100 ms` is $0.1 + 0.2 + 0.4 + 0.8 + 1.6 + 2.0 + 2.0 = 7.1\text{ s}$, ample margin for transient loss bursts or 150 ms+ delayed ACKs.
- If the Hub crashes, finishes, or drops a partitioned worker, stopping after 6 resends guarantees the worker never retransmits indefinitely or leaks `pending` state.

### 5.2.4 Hub Late Re-ACK Grace Loop (`finish()`)

When the Hub completes the final task, the last `ACK_RESULT` datagrams may still be delayed (150 ms outbound) or lost (10% loss). If the Hub closed its UDP socket immediately, workers would retransmit into a closed port until reaching `MAX_RESENDS`.

Therefore, `Dispatcher.finish()` in `src/server.py` records `total_completion_time_s` immediately at completion and then executes a **late re-ACK grace loop** (`finish_grace`, default `0.6 s`, `0.8 s` under `delayack`):
- Continues calling `receive()` and `endpoint.flush()` during the grace window.
- Any late or retransmitted `TASK_RESULT` for an already-completed `Task_ID` hits the Hub's completion ledger, increments `duplicate_results_dropped` and `late_reacks_sent`, and replies with a fresh `ACK_RESULT` (`note="late_reack"`) without recounting the task.
- Calls `endpoint.drain_outbound()` before closing the UDP socket so all queued delayed outbound ACKs are transmitted.

---

## 5.4 Duplicate Suppression at the Node

While the Hub's completion ledger guarantees at-most-once *result counting* globally, each compute node guarantees **at-most-once execution per worker** using an in-memory result cache (`self.results: dict[int, bytes]`) keyed by `Task_ID` (`on_task`, `send_result`, `wait_for_ack`, and `on_ack` in `src/worker.py`).

### 5.4.1 Node State Tables

| Table | Key → Value | Role |
| --- | --- | --- |
| `results` | `Task_ID -> result_bytes` (5 B) | Per-run cache of computed task answers |
| `pending` | `Task_ID -> PendingResult` | Unacknowledged results tracking `attempt`, `first_sent`, `last_sent`, `timeout`, `resends` |
| `acknowledged` | `set[Task_ID]` | Tasks whose `ACK_RESULT` passed `ReceiptTag` verification |

### 5.4.2 Handling Duplicate `TASK_DISPATCH` Messages

1. **Cache Miss (`task_id not in results`):** The worker runs `solve_task(payload)`, caches `results[task_id] = payload`, increments `executions`, sends `TASK_RESULT` (`note="computed"`), and calls `wait_for_ack()`.
2. **Cache Hit, Unacknowledged (`task_id in results` and `task_id not in acknowledged`):** The worker skips computation (`executions` unchanged, `cache_hits += 1`, logs `cached_result_used`), re-sends the cached `TASK_RESULT` (`note="cached_reused"`), and updates `pending[task_id]` via `wait_for_ack()`. Crucially, `wait_for_ack()` **preserves the existing `resends` counter** so duplicate dispatches never reset the 6-resend cap or falsely re-enable RTT sampling under Karn's rule.
3. **Cache Hit, Already Acknowledged (`task_id in acknowledged`):** The worker skips computation (`cache_hits += 1`), replies once from cache (`note="cached"`), and **does not** re-arm `pending`.

### 5.4.3 `ReceiptTag` Verification on `ACK_RESULT`

When an `ACK_RESULT` arrives (`on_ack`), the worker verifies:

$$\text{received\_tag} \stackrel{?}{=} \text{CRC32}\!\Big(\text{uint32\_be}(\text{Task\_ID}) \;\|\; \text{results}[\text{Task\_ID}]\Big)$$

Only an exact match clears `pending[task_id]` and marks `task_id` in `acknowledged`. Mismatched tags are logged (`wrong_receipt_tag`) and ignored.

---

## 7. Example Use Case Walkthrough

This walkthrough traces a measured Delayed ACKs run (`delay 150 ms` on Hub outbound only via `tests/run_delayack_yahia.py --netem emulator --tasks 20`, 4 workers, `INITIAL_RTO = 100 ms`, seed `6101`).

### 7.1 Measured End-to-End Trace (`Task_ID = 1` Retransmission & `Task_ID = 5` RTO Convergence)

| Step | UTC Time | Direction & Message | `Task_ID` | `Att` | Size | Payload CRC32 | Protocol Action |
| ---: | --- | --- | ---: | ---: | ---: | --- | --- |
| 1 | `14:44:25.934` | Hub → W1 `TASK_DISPATCH` | `1` | `1` | 28 B | `0x492e2e3c` | Queued with `150 ms` outbound delay |
| 2 | `14:44:26.092` | W1 receives `TASK_DISPATCH` | `1` | `1` | 28 B | `0x492e2e3c` | Arrives (+158 ms); W1 computes `value = 117` and caches `results[1]` |
| 3 | `14:44:26.092` | W1 → Hub `TASK_RESULT` | `1` | `1` | 21 B | `0xdb2d5b1e` | `note=computed`; arms timer (`INITIAL_RTO = 100 ms`) |
| 4 | `14:44:26.092` | Hub receives `TASK_RESULT` | `1` | `1` | 21 B | `0xdb2d5b1e` | Hub records `Task 1` once; queues `ACK_RESULT` (`150 ms` outbound delay) |
| 5 | `14:44:26.212` | W1 → Hub `TASK_RESULT` | `1` | `1` | 21 B | `0xdb2d5b1e` | **`note=retransmission 1`** (`120 ms > 100 ms`); timeout doubles to `200 ms`, `backed_off_rto = 200 ms` |
| 6 | `14:44:26.212` | Hub receives duplicate `TASK_RESULT` | `1` | `1` | 21 B | `0xdb2d5b1e` | `Task 1` already completed → `duplicate_results_dropped += 1`; queues repeated `ACK_RESULT` (`150 ms`) |
| 7 | `14:44:26.254` | W1 receives `ACK_RESULT` | `1` | `1` | 20 B | `0x3896b685` | Original ACK arrives (+162 ms). `ReceiptTag` verified. **Resends stop immediately.** Because `resends = 1`, Karn's rule skips `add_rtt()` (`SRTT = None`, `RTO = 200 ms`). |
| 8 | `14:44:26.371` | W1 receives `ACK_RESULT` | `1` | `1` | 20 B | `0x3896b685` | Repeated ACK from Step 6 arrives; `Task 1` already acknowledged (`resends = -1`), safely ignored |
| 9 | `14:44:26.565` | Hub → W1 `TASK_DISPATCH` | `5` | `1` | 28 B | `0x274b977d` | Next task for W1 (queued `150 ms`) |
| 10 | `14:44:26.749` | W1 → Hub `TASK_RESULT` | `5` | `1` | 21 B | `0xc2366a5f` | `note=computed`; armed with Karn's persisted `RTO = 200 ms` |
| 11 | `14:44:26.905` | W1 receives `ACK_RESULT` | `5` | `1` | 20 B | `0x6279b801` | Arrives in `156 ms < 200 ms` with **`resends = 0`**. `add_rtt(156 ms)` initializes `SRTT = 156.0 ms`, `RTTVAR = 78.0 ms`, `RTO = 468.0 ms`. |
| 12 | `14:44:29.099` | Hub completes final task (`20`) | `20` | `1` | 20 B | `0xf3a3625d` | Hub enters `finish()` 800 ms late re-ACK grace loop (`14:44:29.099` → `14:44:29.916`) so final delayed ACKs arrive cleanly (`abandoned_acks = 0`, `worker_1_total_resends = 1`). |

### 7.2 Sequence Flow

```text
Worker 1 (RTO=100ms)                                Command Hub (150ms outbound delay)
   |<-- TASK_DISPATCH (Task 1, Att 1) -------------|  14:44:26.092
   |--- TASK_RESULT (Task 1, computed) ----------->|  14:44:26.092 (arms 100ms timer)
   |                                               |-- records Task 1 once, queues ACK (+150ms)
   |  [100ms RTO expires before late ACK arrives]  |
   |--- TASK_RESULT (Task 1, retransmission 1) --->|  14:44:26.212 (RTO -> 200ms)
   |                                               |-- duplicate_results_dropped += 1, queues re-ACK
   |<-- ACK_RESULT (Task 1, ReceiptTag OK) --------|  14:44:26.254 (resends STOP; Karn skips RTT)
   |<-- ACK_RESULT (Task 1, duplicate ACK) --------|  14:44:26.371 (already ACKed; ignored)
   |<-- TASK_DISPATCH (Task 5, Att 1) -------------|  14:44:26.749
   |--- TASK_RESULT (Task 5, computed) ----------->|  14:44:26.749 (uses backed-off RTO=200ms)
   |<-- ACK_RESULT (Task 5, ReceiptTag OK) --------|  14:44:26.905 (RTT=156ms, resends=0 -> RTO=468ms)
   |  ... remaining tasks finish with 0 resends    |
```

### 7.3 Real Linux `.pcap` Appendix Procedure

Once the team's Phase 2 code is merged and executed on a Linux VM with real `tc netem` and `tcpdump`, replace or append the trace above with the kernel-captured `.pcap` excerpt (at least 2 runs per scenario):

```bash
# Run Delayed ACKs with real tc netem + automatic tcpdump capture:
sudo python3 tests/run_delayack_yahia.py --netem real --tasks 1000 --out results_real/raw/delayack_run01

# Extract TASK_RESULT -> resend -> late ACK_RESULT excerpt directly from capture.pcap:
python3 tests/run_delayack_yahia.py --pcap results_real/raw/delayack_run01/capture.pcap
```
