"""Clock, config and priority mux."""

from __future__ import annotations

import threading
import time

import pytest

from payload_chain.common import config as C
from payload_chain.common.clock import RealClock, SkewedClock, VirtualClock, wait_event
from payload_chain.common.mux import PRIO_FILE, PRIO_TM, PriorityMux, TokenBucket


def test_virtual_clock_advances_only_when_told():
    c = VirtualClock(100.0)
    assert c.now() == 100.0
    c.sleep(2.5)
    assert c.now() == 102.5
    c.set(50.0)                   # never goes backwards
    assert c.now() == 102.5


def test_skewed_clock_and_wait_event():
    r = RealClock()
    s = SkewedClock(r, 100.0)
    assert abs(s.now() - r.now() - 100.0) < 0.05
    ev = threading.Event()
    threading.Timer(0.05, ev.set).start()
    t0 = time.perf_counter()
    assert wait_event(r, ev, 5.0) is True
    assert time.perf_counter() - t0 < 1.0
    v = VirtualClock(0.0)
    assert wait_event(v, threading.Event(), 3.0) is False and v.now() == 3.0


def test_config_profiles_load():
    cfg = C.load()
    assert cfg.profile == "localhost" and cfg.endpoints.obc_host == "127.0.0.1"
    hw = C.load(profile="hardware")
    assert hw.endpoints.bind_host == "0.0.0.0" and hw.endpoints.obc_tmtc_port == cfg.endpoints.obc_tmtc_port
    assert cfg.site["camera"]["driver"] in ("synthetic", "file", "opencv", "libcamera", "twin", "replay")
    c2 = cfg.replace(chunk_size=512, obc_tmtc_port=0)
    assert c2.chain.chunk_size == 512 and c2.endpoints.obc_tmtc_port == 0 and cfg.chain.chunk_size == 1024
    with pytest.raises(KeyError):
        C.load(profile="nope")
    with pytest.raises(KeyError):
        cfg.replace(bogus=1)


def test_token_bucket_rate():
    b = TokenBucket(1000.0, 500)
    assert b.allow(500, 0.0)
    assert not b.allow(100, 0.05)          # 50 bytes refilled
    assert abs(b.wait_time(100, 0.05) - 0.05) < 1e-9
    assert b.allow(100, 0.1)


def test_mux_strict_priority_over_chunks():
    m = PriorityMux()
    for i in range(5):
        m.push(PRIO_FILE, f"c{i}", 1000)
    m.push(PRIO_TM, "tm0", 100)
    assert m.pop(0.0) == (PRIO_TM, "tm0")
    assert m.pop(0.0) == (PRIO_FILE, "c0")


def test_mux_fifo_baseline_keeps_order():
    m = PriorityMux(fifo=True)
    m.push(PRIO_FILE, "c0", 1000)
    m.push(PRIO_TM, "tm0", 100)
    assert m.pop(0.0) == (PRIO_FILE, "c0")


def test_mux_paces_chunks_but_not_tm():
    m = PriorityMux(chunk_rate_bps=10_000, chunk_burst_bytes=1000)
    for i in range(3):
        m.push(PRIO_FILE, f"c{i}", 1000)
    assert m.pop(0.0) == (PRIO_FILE, "c0")
    assert m.pop(0.01) is None                      # bucket empty
    m.push(PRIO_TM, "tm", 100)
    assert m.pop(0.01) == (PRIO_TM, "tm")            # telemetry is never paced
    assert abs(m.next_ready_in(0.01) - 0.09) < 1e-6
    assert m.pop(0.1) == (PRIO_FILE, "c1")
