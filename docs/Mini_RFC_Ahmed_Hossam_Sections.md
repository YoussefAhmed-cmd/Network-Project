# FleetGuard-RJDAP v1 — Mini-RFC Contribution (Ahmed Hossam)

**Assigned sections:** 4.5 Results and acknowledgements; 5.1 Exactly-once registration; 6.3 Metrics; 6.6 Results.

## 4.5 Results and acknowledgements

A worker sends `TASK_RESULT` with its task ID, worker ID, attempt number, and result bytes. The hub validates that the task was dispatched and that the result matches the expected value. On the first valid result, the hub records the result in its completion ledger and adds exactly one task row to `metrics/tasks.csv`. It replies with `ACK_RESULT` containing a `ReceiptTag`.

The ReceiptTag is CRC32 over the big-endian 32-bit task ID concatenated with the result payload. The worker recomputes this value using its cached result and accepts the ACK only when the values match. A repeated result for an already completed task increments `duplicate_results_dropped`, does not add another task row, and receives another ACK so a worker whose earlier ACK was lost can stop retransmitting.

The tag binds an ACK to a task and result for accidental mismatch detection; CRC32 is not a cryptographic authentication mechanism.

## 5.1 Exactly-once registration

The hub's `completed` map is the run's result ledger, keyed by task ID. Processing a valid first result adds that task to the map and appends its single task row. Later results for the same task take the duplicate path: the hub counts and logs the duplicate, re-ACKs it, and leaves the ledger and task rows unchanged. This provides at-most-once result counting within one hub process/run while allowing ACK recovery.

The ledger is in memory during execution and is written to `metrics/tasks.csv` at shutdown. It is not a crash-persistent transactional database; a hub process crash before writing output can lose run state. Worker-side result caching also prevents recomputation when a task is dispatched again to the same worker during the run.

## 6.3 Metrics

Each run writes `metrics/summary.json` and `metrics/summary.csv`, including `completed_tasks`, `unique_results_counted`, `duplicate_results_dropped`, `late_reacks_sent`, packet counts, reassignment counts, and completion time. `metrics/tasks.csv` contains one row per accepted task, including accepted worker, attempt count, reassignment count, and elapsed time.

The experiment runner reports min/median/max for `duplicate_results_dropped` and `reassigned_task_count` across the runs executed for each scenario. It saves those values to `metric_summary.csv` next to `runs.csv`. Duplicate counts vary with the timing and loss of result/ACK datagrams: a lost or delayed ACK can cause a worker resend, which the hub safely suppresses and re-ACKs. Scenarios without such retries may report zero duplicates.

## 6.6 Results

The repository includes five baseline emulator runs aggregated in `results/baseline_5_runs/aggregate.json`: all runs passed, with 1,000 tasks per run and completion time from 1.021 s (minimum) to 1.6457 s (maximum), median 1.141 s. These are baseline measurements without netem and do not establish duplicate-suppression behavior under severe loss.

The assigned severe-loss result table must be filled after the real Linux experiment completes. Run once per scenario, five runs each, on the shared Linux host/VM and retain the raw output and packet captures:

| Scenario | Runs | `duplicate_results_dropped` min / median / max | Evidence |
| --- | ---: | --- | --- |
| Baseline | 5 | pending real Phase 2 runs | `runs.csv`, per-run metrics |
| Severe loss (10%) | 5 | pending real netem runs | duplicate `TASK_RESULT` followed by `ACK_RESULT` in packet capture |
| Worker crash | 5 | pending real Phase 2 runs | reassigned task completed by another worker |
| Delayed ACKs | 5 | pending real netem runs | resend followed by late `ACK_RESULT` |
| Reordering | 5 | pending real netem runs | out-of-order fragments reassembled |

After executing a scenario batch, `metric_summary.csv` records the computed statistics for the runs in that invocation. Repeat the commands for each scenario as assigned and combine the resulting rows for the final table. Explain variation from the observed packet/reassignment events rather than treating the emulator baseline as netem evidence.
