"""End-to-end: ground -> OBC -> payload -> image back to ground with matching SHA-256.

* in-process harness (deterministic, SIMULATED): all channel modes and routes;
* real sockets on localhost (three runtimes in this process, ephemeral ports, TCP and UDP image paths).
"""

from __future__ import annotations

import hashlib
import time

import pytest

from payload_chain.common import config as C
from payload_chain.common.clock import RealClock
from payload_chain.harness import Chain
from payload_chain.obc.adcs_source import SyntheticAdcs
from payload_chain.payload.camera import SyntheticCamera
from payload_chain.runtime import GroundRuntime, ObcRuntime, PayloadRuntime


def _sha_on_card(ch: Chain, name: str) -> str:
    return hashlib.sha256((ch.dir / "payload_sd" / "images" / name).read_bytes()).hexdigest()


@pytest.mark.parametrize("mode,route", [("dual", "direct"), ("exclusive", "direct"), ("dual", "via_obc"),
                                        ("exclusive", "via_obc")])
def test_chain_in_process(tmp_path, mode, route):
    cfg = C.load().replace(channel_mode=mode, image_route=route)
    ch = Chain(cfg, tmp_path)
    ch.run(1.0)
    ch.tc("CAPTURE", rel_s=15)
    assert ch.run_until(lambda: bool(ch.ground.images) and ch.payload.up.state == "IDLE", 40)
    ch.run(1.0)
    img = ch.ground.latest_image()
    assert img["sha256"] == img["sha256_sent"] == _sha_on_card(ch, img["name"])
    stages = [a["stage"] for a in ch.ground.acks if a["op"] == "CAPTURE"]
    assert stages == ["accepted", "released", "executed"]
    assert ch.obc.arb.counters["grants"] == 1 and ch.obc.arb.counters["releases"] == 1
    assert (tmp_path / "ground_rx" / img["name"]).read_bytes() == \
        (tmp_path / "payload_sd" / "images" / img["name"]).read_bytes()


def _start_sockets(tmp_path, **over):
    cfg = C.load().replace(obc_tmtc_port=0, obc_bus_port=0, ground_downlink_port=0, **over)
    obc = ObcRuntime(cfg, SyntheticAdcs(), tmp_path / "obc_state").start()
    cfg = cfg.replace(obc_tmtc_port=obc.ports["tmtc"], obc_bus_port=obc.ports["bus"])
    ground = GroundRuntime(cfg, tmp_path / "ground_rx").start()
    cfg = cfg.replace(ground_downlink_port=ground.ports["downlink"])
    payload = PayloadRuntime(cfg, SyntheticCamera(), tmp_path / "payload_sd").start()
    assert ground.tmtc.wait_connected(5) and payload.bus.wait_connected(5)
    return obc, ground, payload


def _wait(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize("transport,route", [("tcp", "direct"), ("udp", "direct"), ("tcp", "via_obc")])
def test_chain_over_localhost_sockets(tmp_path, transport, route):
    obc, ground, payload = _start_sockets(tmp_path, image_transport=transport, image_route=route, tm_rate_hz=5.0)
    try:
        _wait(lambda: len(ground.core.tm) >= 2, 5)
        ground.send_tc("CAPTURE", rel_s=1.0)
        assert _wait(lambda: bool(ground.core.images), 20), [e["text"] for e in ground.core.events]
        img = ground.core.latest_image()
        card = (tmp_path / "payload_sd" / "images" / img["name"]).read_bytes()
        assert img["sha256"] == hashlib.sha256(card).hexdigest() == img["sha256_sent"]
        rel = obc.core.releases[0]
        assert abs(rel["err_s"]) < 0.05                        # LOCALHOST real clock
        assert _wait(lambda: obc.core.arb.state == "TMTC_ACTIVE" and obc.core.arb.counters["releases"] == 1, 10)
    finally:
        payload.stop()
        ground.stop()
        obc.stop()


def test_clock_offset_estimate_and_absolute_tag(tmp_path):
    """Ground computes an absolute OBC tag from telemetry when the OBC clock is 100 s ahead (harness)."""
    cfg = C.load()
    ch = Chain(cfg, tmp_path, obc_skew_s=100.0)
    ch.run(2.0)
    off = ch.ground.obc_offset_s
    assert 99.99 < off < 100.01
    target_ground = ch.clock.now() + 15.0
    ch.tc("CAPTURE", abs_t=ch.ground.abs_tag_for(target_ground))
    assert ch.run_until(lambda: bool(ch.obc.releases), 20)
    assert abs(ch.obc.releases[0]["t_release"] - 100.0 - target_ground) < 0.02


def test_real_clock_is_default(tmp_path):
    assert isinstance(ObcRuntime(C.load().replace(obc_tmtc_port=0, obc_bus_port=0), SyntheticAdcs(),
                                 tmp_path).clock, RealClock)
