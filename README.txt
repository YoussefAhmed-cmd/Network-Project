CSE361 - COMPUTER NETWORKS | FALL 2026
PROJECT 2 - RJDAP (Distributed Fleet Defense)
PHASE 3: FINAL SUBMISSION
============================================================
Protocol: FleetGuard-RJDAP v1 (UDP)
Team 31: Youssef Ahmed, Ahmed Hossam, Ahmed Hashem, Khaled, Yahia
Student IDs: [ADD IDS]

FINAL DEMO VIDEO LINK (anyone with the link can view):
ADD LINK HERE

------------------------------------------------------------
1) WHAT IS IN THIS FOLDER
------------------------------------------------------------
src/protocol.py        16-byte header, CRC32, fragmentation, ReceiptTag
src/server.py          Command Hub: registration, dispatch, lease timeout,
                       reassignment, exactly-once ledger, metrics
src/worker.py          Worker: join, heartbeats, compute, result cache,
                       adaptive RTO retransmission
src/netlog.py          UDP socket wrapper, packet CSV log, built-in emulator
run_experiments.py     Runs one or more test scenarios (1 hub + 4 workers)
run_experiments.sh     Runs every scenario 5 times, then analyze.py
analyze.py             min/median/max summary and plots from runs.csv
tests/                 Unit tests and the Phase 1 baseline runner
results/final/         Final measurements (see section 5)
docs/Mini_RFC_Final.pdf           Final Mini-RFC
docs/Technical_Report.pdf         Technical report
docs/FleetGuard_Slides.pptx       Presentation slides
docs/Demo_Video_Script.md         Who says what in the video

------------------------------------------------------------
2) REQUIREMENTS
------------------------------------------------------------
- Python 3.10 or newer. The protocol uses only the standard library.
- Linux for the netem tests: iproute2 (tc) and tcpdump, run as root.
- matplotlib only for the plots:  pip install matplotlib
- Windows works for the code, the unit tests and the tests without netem.
  Use "py" or "python" instead of "python3" on Windows.

------------------------------------------------------------
3) QUICK START
------------------------------------------------------------
Unit tests (34 tests, Linux or Windows):

    python3 -m unittest discover -s tests

One baseline run, no root needed:

    python3 run_experiments.py --scenarios baseline --runs 1

Manual run in five terminals:

    python3 src/server.py --port 9000 --tasks 1000 --output results/manual
    python3 src/worker.py --id 1 --port 9000      (and --id 2, 3, 4)

------------------------------------------------------------
4) REPRODUCING ALL RESULTS (LINUX)
------------------------------------------------------------
    sudo apt install iproute2 tcpdump python3-matplotlib
    sudo ./run_experiments.sh

This runs every scenario 5 times with 1 hub, 4 workers and 1,000 tasks,
saves a pcap of every run, and then writes the summary and the plots.
Run N uses seed N. One scenario at a time:

    sudo python3 run_experiments.py --netem real --scenarios loss10 --runs 5 --out results/final/runs
    python3 analyze.py --runs results/final/runs.csv

Scenario   netem command on lo (added and removed by the script)
---------  -----------------------------------------------------------
baseline   none
crash      none; worker 1 is killed (SIGKILL) after 300 results
loss10     tc qdisc add dev lo root netem loss 10% seed N
loss2/5    same with loss 2% / 5% (extra points for the loss plot)
delayack   tc qdisc add dev lo root handle 1: prio bands 4
           tc qdisc add dev lo parent 1:4 handle 40: netem delay 150ms
           tc filter add dev lo parent 1: protocol ip u32 match ip protocol 17 0xff
              match ip sport 5000 0xffff flowid 1:4     (hub outbound only)
reorder    tc qdisc add dev lo root netem delay 10ms 10ms seed N
remove     tc qdisc del dev lo root

The exact commands of every run are in its commands.txt. If a run is
interrupted, remove the rules with: sudo tc qdisc del dev lo root

Without root (Windows or Linux), the built-in emulator gives the same
impairments in software, e.g.:
    python src/server.py --port 9000 --loss 0.10 --seed 1
    python src/worker.py --id 1 --port 9000 --loss 0.10 --seed 2

------------------------------------------------------------
5) RESULT FILES
------------------------------------------------------------
results/final/runs.csv              one row per run (all scenarios)
results/final/summary.md, .csv      min/median/max per scenario
results/final/plots/*.png           plots used in the report
results/final/runs/<UTC>_<scenario>_seed<N>/
    commands.txt                    netem commands of this run
    metrics/summary.json            metrics of this run
    metrics/tasks.csv               one row per task: worker, attempts,
                                    reassignments, time
    logs/server.jsonl, worker_*.jsonl   timestamped events
    logs/*_packets.csv              every packet sent and received
    capture.pcap                    tcpdump of UDP port 5000

To keep the submission small, logs/ and capture.pcap are kept for runs 1
and 2 of each scenario; runs 3-5 keep commands.txt and metrics/.

Measured on: Ubuntu in WSL2 (kernel 6.18), loopback interface, Python 3.

------------------------------------------------------------
6) PROTOCOL IN SHORT
------------------------------------------------------------
- Header (16 bytes, struct "!2sBBIHHI"): Magic "FG", Version 1, MsgType,
  Task_ID, Worker_ID, Attempt_Num, Payload_Checksum (CRC32 of payload).
- Messages: WORKER_JOIN=1, HEARTBEAT=2, TASK_DISPATCH=3, TASK_RESULT=4,
  ACK_RESULT=5. Datagrams are at most 512 bytes; a 1,203-byte job is sent
  as 3 fragments.
- Own mechanisms: Ready Credit in JOIN/HEARTBEAT, and the ReceiptTag
  CRC32(Task_ID || result) in ACK_RESULT.
- Hub lease per worker: min(2 s, Mean + max(50 ms, 4 Dev) + 400 ms);
  500 ms before the first sample. A worker silent for 1 s is dead.
- Worker resend timer: RTO = SRTT + max(25 ms, 4 RTTVAR), 100 ms at first,
  doubling, at most 6 resends.
- Each task result is counted once; a repeated result gets another ACK.
