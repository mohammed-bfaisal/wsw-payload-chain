"""Time-tag release policy (SCA_SendCommand / SC_BeginAts ideas) and the queue: skip-if-past, cancel, reschedule."""

from __future__ import annotations

import threading
import time

import pytest

from payload_chain.common.clock import RealClock, VirtualClock
from payload_chain.obc.scheduler import TimeTagQueue
from payload_chain.obc.time_tag import (
    LATE_TOLERANCE_S,
    AtsEntry,
    Decision,
    begin_ats,
    release_decision,
    resolve_tag,
    sleep_until,
    wait_chunk,
)


def test_relative_and_absolute_tags():
    assert resolve_tag({"rel_s": 15}, 100.0) == 115.0
    assert resolve_tag({"abs_t": 250.5}, 100.0) == 250.5
    for bad in ({}, {"rel_s": 1, "abs_t": 2}):
        with pytest.raises(ValueError):
            resolve_tag(bad, 0.0)


def test_skip_if_past():
    e = AtsEntry(1, 100.0, {})
    assert release_decision(99.0, e) == Decision.WAIT
    assert release_decision(100.0, e) == Decision.SEND
    assert release_decision(100.0 + LATE_TOLERANCE_S, e) == Decision.SEND
    assert release_decision(100.0 + LATE_TOLERANCE_S + 0.01, e) == Decision.SKIP


def test_forced_timeout():
    e = AtsEntry(1, 100.0, {}, force=True, timeout_s=5.0)
    assert release_decision(104.0, e) == Decision.SEND           # late but forced, inside the timeout
    assert release_decision(105.5, e) == Decision.SKIP           # forced, timed out


def test_begin_ats_skips_past():
    es = [AtsEntry(1, 10.0, {}), AtsEntry(2, 30.0, {}), AtsEntry(3, 50.0, {})]
    kept, skipped = begin_ats(es, 35.0)
    assert [e.cmd_number for e in kept] == [3] and [e.cmd_number for e in skipped] == [1, 2]
    assert all(e.status == "SKIPPED" and "earlier than ATS start" in e.note for e in skipped)


def test_chunked_wait():
    assert wait_chunk(0.0, 25.0, 10.0) == 10.0 and wait_chunk(20.0, 25.0, 10.0) == 5.0
    assert wait_chunk(25.0, 25.0, 10.0) == 0.001
    clk = VirtualClock(0.0)
    assert sleep_until(clk, 25.0, threading.Event(), 10.0)
    assert clk.now() == pytest.approx(25.0)


def test_chunked_wait_is_interruptible_and_logs_drift():
    clk, stop = RealClock(), threading.Event()
    threading.Timer(0.1, stop.set).start()
    t0 = time.perf_counter()
    assert sleep_until(clk, clk.now() + 30.0, stop, max_pend_s=10.0) is False
    assert time.perf_counter() - t0 < 2.0                      # a 30 s wait stopped after 0.1 s

    class Laggy(VirtualClock):
        def sleep(self, dt):
            self.advance(dt + 0.2)                              # every wake is 200 ms late
    drift: list = []
    sleep_until(Laggy(0.0), 25.0, threading.Event(), 10.0, drift)
    assert drift and all(d["late_s"] == pytest.approx(0.2) for d in drift)


def test_queue_insert_release_cancel_reschedule(tmp_path):
    q = TimeTagQueue(tmp_path)
    a = q.insert({"op": "CAPTURE"}, {"rel_s": 15}, 100.0)
    b = q.insert({"op": "CAPTURE"}, {"abs_t": 130.0}, 100.0)
    c = q.insert({"op": "CAPTURE"}, {"abs_t": 140.0}, 100.0)
    assert (a.time_tag, a.status) == (115.0, "PENDING") and q.next_due_in(100.0) == 15.0
    assert q.cancel(b.cmd_number).status == "CANCELLED"
    q.reschedule(c.cmd_number, {"rel_s": 20}, 101.0)
    assert c.time_tag == 121.0 and c.history[0]["old_tag"] == 140.0
    assert q.poll(114.9) == []
    out = q.poll(115.0)
    assert [e.cmd_number for e in out] == [a.cmd_number] and out[0].status == "RELEASED"
    assert [e.cmd_number for e in q.poll(121.0)] == [c.cmd_number]
    with pytest.raises(KeyError):
        q.cancel(b.cmd_number)


def test_insert_in_past_is_skipped_not_queued():
    q = TimeTagQueue()
    e = q.insert({"op": "CAPTURE"}, {"abs_t": 50.0}, 100.0)
    assert e.status == "SKIPPED" and not q.entries and "in the past" in e.note


def test_reschedule_into_past_skips():
    q = TimeTagQueue()
    e = q.insert({"op": "CAPTURE"}, {"rel_s": 10}, 100.0)
    q.reschedule(e.cmd_number, {"abs_t": 10.0}, 101.0)
    assert e.status == "SKIPPED" and not q.entries


def test_late_poll_skips_and_reports():
    q = TimeTagQueue()
    q.insert({"op": "CAPTURE"}, {"rel_s": 10}, 100.0)
    out = q.poll(112.0)                                          # the OBC was busy/asleep for 2 s past the tag
    assert out[0].status == "SKIPPED" and "late by" in out[0].note


def test_persistence_across_restart(tmp_path):
    q = TimeTagQueue(tmp_path)
    q.insert({"op": "CAPTURE"}, {"abs_t": 110.0}, 100.0)
    q.insert({"op": "CAPTURE"}, {"abs_t": 200.0}, 100.0)
    q2 = TimeTagQueue(tmp_path)
    skipped = q2.load(150.0)                                     # rebooted at t=150: the 110 entry passed
    assert [e.time_tag for e in skipped] == [110.0] and [e.time_tag for e in q2.entries] == [200.0]
    assert q2.new_number() == 3
