"""Time-tag accuracy: "image at now + 15 s".

* virtual clock (harness, SIMULATED): release within one harness step of the tag; exposure within bus latency;
* REAL clock over localhost sockets (LOCALHOST): the measured error is printed and written to
  docs/evidence/time_tag_localhost.json; stated tolerance: release within 30 ms after the tag (never early) and
  exposure start within 60 ms of the tag on a Windows laptop (timer granularity ~15.6 ms);
* skewed OBC clock (+100 s): the ground converts its own target time to an absolute OBC tag from telemetry.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from payload_chain.common import config as C
from payload_chain.harness import Chain

from .test_e2e import _start_sockets, _wait

RELEASE_TOL_S = 0.030
EXPOSURE_TOL_S = 0.060
_REPO = Path(__file__).resolve().parents[2]
# committed evidence is rewritten only on request (PC_WRITE_EVIDENCE=1); normal runs write under reports/
_EV_DIR = _REPO / "docs" / "evidence" if os.environ.get("PC_WRITE_EVIDENCE") else _REPO / "reports"
EVIDENCE = _EV_DIR / "time_tag_localhost.json"


def test_virtual_clock_now_plus_15(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.run(0.5)
    t_cmd = ch.clock.now()
    ch.tc("CAPTURE", rel_s=15)
    assert ch.run_until(lambda: bool(ch.payload.captures), 20)
    rel = ch.obc.releases[0]
    cap = ch.payload.captures[0]
    t_tag = rel["t_tag"]
    assert t_tag == pytest.approx(t_cmd + 15 + ch.links["up"].latency_s, abs=0.002)   # tag set on receipt
    assert 0.0 <= rel["err_s"] <= ch.dt + 1e-9
    assert 0.0 <= cap["t_exposure"] - t_tag <= 0.003                                    # + bus latency


def test_cancel_and_reschedule_end_to_end(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.run(0.5)
    ch.tc("CAPTURE", rel_s=15, cmd_number=41)
    ch.tc("CAPTURE", rel_s=15, cmd_number=42)
    ch.run(1.0)
    ch.tc("CANCEL", cmd_number=41)
    ch.tc("RESCHEDULE", cmd_number=42, rel_s=5)
    ch.run(1.0)
    assert ch.acks("cancelled", 41) and ch.acks("rescheduled", 42)
    assert ch.run_until(lambda: bool(ch.payload.captures), 10)
    ch.run(16.0)
    assert [c["cmd_number"] for c in ch.payload.captures] == [42]
    assert ch.obc.releases[0]["t_tag"] == pytest.approx(ch.acks("rescheduled", 42)[0]["t_tag"])


def test_skip_if_past_end_to_end(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.run(1.0)
    ch.tc("CAPTURE", abs_t=ch.clock.now() - 5.0, cmd_number=7)
    ch.run(1.0)
    sk = ch.acks("skipped", 7)
    assert sk and "in the past" in sk[0]["note"] and not ch.payload.captures


@pytest.mark.slow
def test_real_clock_now_plus_15_localhost(tmp_path):
    obc, ground, payload = _start_sockets(tmp_path, tm_rate_hz=2.0)
    try:
        _wait(lambda: len(ground.core.tm) >= 1, 5)
        ground.send_tc("CAPTURE", rel_s=15.0)
        assert _wait(lambda: bool(payload.core.captures), 25)
        rel = obc.core.releases[0]
        cap = payload.core.captures[0]
        release_err = rel["err_s"]
        exposure_err = cap["t_exposure"] - rel["t_tag"]
        print(f"\nLOCALHOST real clock: release error {release_err * 1000:.2f} ms, "
              f"exposure start - tag {exposure_err * 1000:.2f} ms, ADCS-to-exposure {cap['adcs_dt_s'] * 1000:.2f} ms")
        EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE.write_text(json.dumps({"label": "LOCALHOST (three runtimes, one Windows laptop, real clock)",
                                        "ahead_s": 15.0, "release_err_s": release_err, "exposure_err_s": exposure_err,
                                        "adcs_to_exposure_s": cap["adcs_dt_s"], "measured_utc": time.time(),
                                        "tolerance": {"release_s": RELEASE_TOL_S, "exposure_s": EXPOSURE_TOL_S}},
                                       indent=1), encoding="utf-8")
        assert 0.0 <= release_err <= RELEASE_TOL_S
        assert 0.0 <= exposure_err <= EXPOSURE_TOL_S
    finally:
        payload.stop()
        ground.stop()
        obc.stop()


def test_skewed_obc_clock_absolute_tag_localhost(tmp_path):
    """Real sockets; OBC clock 100 s ahead. The ground's absolute tag (from the telemetry offset) lands on time."""
    from payload_chain.common.clock import RealClock
    from payload_chain.obc.adcs_source import SyntheticAdcs
    from payload_chain.payload.camera import SyntheticCamera
    from payload_chain.runtime import GroundRuntime, ObcRuntime, PayloadRuntime

    cfg = C.load().replace(obc_tmtc_port=0, obc_bus_port=0, ground_downlink_port=0, tm_rate_hz=10.0)
    obc = ObcRuntime(cfg, SyntheticAdcs(), tmp_path / "obc", RealClock(100.0)).start()
    cfg = cfg.replace(obc_tmtc_port=obc.ports["tmtc"], obc_bus_port=obc.ports["bus"])
    ground = GroundRuntime(cfg, tmp_path / "g").start()
    cfg = cfg.replace(ground_downlink_port=ground.ports["downlink"])
    payload = PayloadRuntime(cfg, SyntheticCamera(), tmp_path / "sd").start()
    try:
        assert _wait(lambda: len(ground.core.tm) >= 5, 5)
        off = ground.core.obc_offset_s
        assert 99.95 < off < 100.05
        target = ground.clock.now() + 2.0
        ground.send_tc("CAPTURE", abs_t=ground.core.abs_tag_for(target))
        assert _wait(lambda: bool(obc.core.releases), 10)
        t_rel_ground = obc.core.releases[0]["t_release"] - 100.0
        assert abs(t_rel_ground - target) < 0.06
    finally:
        payload.stop()
        ground.stop()
        obc.stop()
