"""Unit tests for Khaled's Phase 2 part: joining, heartbeats, Ready Credit, and idle time."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import server
from protocol import MsgType, encode_packet, pack_credit, unpack_credit
from server import Dispatcher
from worker import Worker


class FakeEndpoint:
    """Minimal endpoint double that records sent packets and feeds queued datagrams."""

    def __init__(self):
        self.sent = []
        self.inbox = []

    def send(self, data, addr, packet=None, note="", now=None):
        self.sent.append((packet, addr, note))

    def recv(self, timeout):
        if not self.inbox:
            return None
        return self.inbox.pop(0)

    def log_receive(self, *args, **kwargs):
        pass


class JoinHeartbeatCreditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub = Dispatcher("127.0.0.1", 0, 10, Path(tmp.name), 2, 0.5, 1.0, 5)
        self.addCleanup(self.hub.logger.close)
        self.addCleanup(self.hub.packet_log.close)
        self.net = FakeEndpoint()

    def _recv(self, now, kind, worker_id, payload=b"", task_id=0, attempt=0, addr=None):
        source = addr or ("127.0.0.1", 4000 + worker_id)
        raw = encode_packet(kind, task_id, worker_id, attempt, payload)
        self.net.inbox.append((raw, source))
        with mock.patch.object(server.time, "monotonic", return_value=now):
            self.hub.receive(self.net)

    def test_worker_join_registers_and_heartbeat_refreshes_only_known_workers(self):
        # Unknown worker HEARTBEAT must NOT create registration.
        self._recv(0.0, MsgType.HEARTBEAT, 9, pack_credit(1))
        self.assertNotIn(9, self.hub.workers)
        self.assertNotIn(9, self.hub.seen_worker_ids)

        # WORKER_JOIN registers worker 1 and records its credit.
        self._recv(0.1, MsgType.WORKER_JOIN, 1, pack_credit(1))
        self.assertIn(1, self.hub.workers)
        self.assertEqual(self.hub.workers[1].credit, 1)
        self.assertEqual(self.hub.workers[1].last_seen, 0.1)

        # Repeated HEARTBEAT updates last_seen and credit without losing turnaround estimate.
        self.hub.workers[1].add_sample(0.08)
        self._recv(0.4, MsgType.HEARTBEAT, 1, pack_credit(0))
        self.assertEqual(self.hub.workers[1].credit, 0)
        self.assertEqual(self.hub.workers[1].last_seen, 0.4)
        self.assertAlmostEqual(self.hub.workers[1].turnaround, 0.08)

    def test_ready_credit_probation_and_dead_gate_eligibility(self):
        self._recv(0.0, MsgType.WORKER_JOIN, 1, pack_credit(1))
        self._recv(0.0, MsgType.WORKER_JOIN, 2, pack_credit(1))
        self._recv(0.0, MsgType.WORKER_JOIN, 3, pack_credit(0))
        self.assertEqual(self.hub.eligible_workers(0.0), [1, 2])

        # Probation excludes worker 1 until we hear from it again.
        self.hub.workers[1].on_probation = True
        self.assertEqual(self.hub.eligible_workers(0.1), [2])

        # Silence beyond worker_timeout marks worker 2 dead.
        self.hub.check_timers(1.1)
        self.assertTrue(self.hub.workers[2].dead)
        self.assertEqual(self.hub.eligible_workers(1.1), [])

        # Heartbeat with credit=1 restores worker 2 to eligible pool.
        self._recv(1.2, MsgType.HEARTBEAT, 2, pack_credit(1))
        self.assertFalse(self.hub.workers[2].dead)
        self.assertEqual(self.hub.eligible_workers(1.2), [2])

    def test_select_worker_round_robin_and_exclude(self):
        for wid in (1, 2, 3):
            self._recv(0.0, MsgType.WORKER_JOIN, wid, pack_credit(1))
        picks = [self.hub.select_worker(0.0) for _ in range(4)]
        self.assertEqual(picks, [1, 2, 3, 1])

        # Excluding the current worker picks an alternative when available.
        alt = self.hub.select_worker(0.0, exclude=2)
        self.assertNotEqual(alt, 2)

    def test_worker_idle_time_accumulates_only_for_eligible_idle_workers(self):
        self._recv(0.0, MsgType.WORKER_JOIN, 1, pack_credit(1))
        self._recv(0.0, MsgType.WORKER_JOIN, 2, pack_credit(1))
        self._recv(0.0, MsgType.WORKER_JOIN, 3, pack_credit(0))  # not eligible

        # First tick initializes _last_idle_tick without adding idle time.
        self.hub.update_idle_time(1.0)
        self.assertEqual(self.hub.worker_idle_time_s, 0.0)

        # Both workers 1 and 2 are eligible & idle for 0.25 s -> 0.50 s total.
        self.hub.update_idle_time(1.25)
        self.assertAlmostEqual(self.hub.worker_idle_time_s, 0.5)

        # Dispatch 1 job to worker 1; only worker 2 remains eligible & idle for 0.20 s.
        self.hub.dispatch_next(self.net, 1.25)
        self.hub.update_idle_time(1.45)
        self.assertAlmostEqual(self.hub.worker_idle_time_s, 0.7)

    def test_worker_sends_join_and_heartbeat_with_valid_credit(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = Worker(7, ("127.0.0.1", 9999), Path(tmp) / "worker_7.jsonl")
            try:
                fake = FakeEndpoint()
                w.send(fake, MsgType.WORKER_JOIN, payload=pack_credit(1))
                w.send(fake, MsgType.HEARTBEAT, payload=pack_credit(1), note="hb")
                self.assertEqual(len(fake.sent), 2)
                self.assertEqual(fake.sent[0][0].message_type, MsgType.WORKER_JOIN)
                self.assertEqual(unpack_credit(fake.sent[0][0].payload), 1)
                self.assertEqual(fake.sent[1][0].message_type, MsgType.HEARTBEAT)
                self.assertEqual(unpack_credit(fake.sent[1][0].payload), 1)
                self.assertEqual(fake.sent[0][0].worker_id, 7)
            finally:
                w.logger.close()
                w.packet_log.close()


if __name__ == "__main__":
    unittest.main()
