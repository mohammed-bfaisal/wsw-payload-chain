"""Fault injection on the image path: loss, duplication, reordering, WiFi drop, payload crash + resume, OBC restart.

Survivable cases must deliver a bit-identical image (SHA-256 of the ground file == SHA-256 on the payload card).
Unrecoverable cases must be reported cleanly: FAILED on both ends with a reason, channel released, TM continuing.
Harness cases are SIMULATED; the socket cases are LOCALHOST.
"""

from __future__ import annotations

import hashlib

import pytest

from payload_chain.common import config as C
from payload_chain.harness import Chain, LinkModel

from .test_e2e import _start_sockets, _wait


def _card_sha(ch: Chain, name: str) -> str:
    return hashlib.sha256((ch.dir / "payload_sd" / "images" / name).read_bytes()).hexdigest()


def _ground_sha(ch: Chain, name: str) -> str:
    return hashlib.sha256((ch.dir / "ground_rx" / name).read_bytes()).hexdigest()


def _capture(ch: Chain, rel: float = 1.0) -> None:
    ch.run(0.5)
    ch.tc("CAPTURE", rel_s=rel)


def _assert_identical(ch: Chain) -> dict:
    img = ch.ground.latest_image()
    assert img is not None, [e["text"] for e in ch.ground.events]
    assert _ground_sha(ch, img["name"]) == _card_sha(ch, img["name"]) == img["sha256"]
    return img


@pytest.mark.parametrize("mode", ["dual", "exclusive"])
@pytest.mark.parametrize("faults", [
    dict(loss=0.10), dict(loss=0.30), dict(dup=0.25), dict(reorder=0.25, reorder_delay_s=0.03),
    dict(loss=0.15, dup=0.15, reorder=0.15, jitter_s=0.01),
], ids=["loss10", "loss30", "dup25", "reorder25", "mixed"])
def test_lossy_image_path_bit_identical(tmp_path, mode, faults):
    cfg = C.load().replace(channel_mode=mode)
    ch = Chain(cfg, tmp_path, file_faults=LinkModel(latency_s=0.003, seed=11, **faults))
    _capture(ch)
    assert ch.run_until(lambda: bool(ch.ground.images) and ch.payload.up.state == "IDLE", 90)
    img = _assert_identical(ch)
    if faults.get("loss"):
        assert img["nak_rounds"] >= 1 and ch.payload.up.transfers[-1]["retransmitted"] > 0


def test_via_obc_route_with_loss(tmp_path):
    cfg = C.load().replace(image_route="via_obc")
    ch = Chain(cfg, tmp_path, file_faults=LinkModel(latency_s=0.003, loss=0.2, seed=5))
    _capture(ch)
    assert ch.run_until(lambda: bool(ch.ground.images), 90)
    _assert_identical(ch)


def test_wifi_drop_mid_transfer(tmp_path):
    ch = Chain(C.load(), tmp_path, file_faults=LinkModel(latency_s=0.003, seed=2))
    _capture(ch)
    assert ch.run_until(lambda: ch.payload.up.state == "SENDING" and ch.payload.up.sender.bytes_sent > 40_000, 20)
    t = ch.clock.now()
    ch.file_faults.down.append((t, t + 4.0))                 # 4 s outage of the image path in mid-transfer
    assert ch.run_until(lambda: bool(ch.ground.images), 60)
    img = _assert_identical(ch)
    assert ch.file_faults.stats["outage"] > 0 and img["t_complete"] > t + 4.0


def test_payload_crash_and_restart_resumes_from_stored_chunks(tmp_path):
    ch = Chain(C.load(), tmp_path)
    _capture(ch)
    assert ch.run_until(lambda: ch.payload.up.state == "SENDING" and ch.payload.up.sender.bytes_sent > 80_000, 20)
    rx = next(iter(ch.ground.receivers.values()))
    before = rx.chunks.covered()
    ch.crash_payload()
    ch.run(2.0)
    ch.restart_payload()                                      # rebuilds from the card's outbox
    assert ch.run_until(lambda: bool(ch.ground.images) and ch.payload.up.state == "IDLE", 60)
    img = _assert_identical(ch)
    resumed = ch.payload.up.transfers[-1]
    size = img["size"]
    missing_chunks = -(-(size - before) // C.load().chain.chunk_size)
    assert resumed["state"] == "DONE"
    assert resumed["retransmitted"] <= missing_chunks + 2     # only the gaps travel again, not the whole image
    assert ch.obc.arb.state == "TMTC_ACTIVE"


def test_payload_crash_before_capture_completes_is_reported(tmp_path):
    """Crash while the capture command is in flight: the command is lost; the OBC reports the release, the
    operator sees no CAPTURE 'executed' ack and can re-command (clean, not silent)."""
    ch = Chain(C.load(), tmp_path)
    ch.run(0.5)
    ch.tc("CAPTURE", rel_s=1.0, cmd_number=5)
    ch.run(1.0)
    ch.crash_payload()
    ch.run(1.0)
    ch.restart_payload()
    ch.run(3.0)
    assert ch.acks("released", 5) and not ch.acks("executed", 5)


def test_obc_restart_keeps_time_tag(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.run(0.5)
    ch.tc("CAPTURE", rel_s=10.0, cmd_number=9)
    ch.run(2.0)
    tag = ch.acks("accepted", 9)[0]["t_tag"]
    ch.restart_obc(down_s=1.0)                                # reboot, queue reloaded from obc_state/ats.json
    assert ch.obc.boot_count == 2
    assert ch.run_until(lambda: bool(ch.ground.images), 30)
    assert abs(ch.obc.releases[0]["t_release"] - tag) < 0.01
    _assert_identical(ch)


def test_obc_down_past_the_tag_reports_skip(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.run(0.5)
    ch.tc("CAPTURE", rel_s=3.0, cmd_number=11)
    ch.run(1.0)
    ch.restart_obc(down_s=5.0)                                # the tag passed while the OBC was down
    ch.run(1.0)
    sk = ch.acks("skipped", 11)
    assert sk and "earlier than ATS start" in sk[0]["note"] and not ch.payload.captures


def test_obc_restart_mid_transfer(tmp_path):
    ch = Chain(C.load(), tmp_path)
    _capture(ch)
    assert ch.run_until(lambda: ch.payload.up.state == "SENDING" and ch.payload.up.sender.bytes_sent > 60_000, 20)
    ch.restart_obc(down_s=0.5)
    assert ch.run_until(lambda: bool(ch.ground.images) and ch.payload.up.state == "IDLE", 60)
    _assert_identical(ch)
    assert ch.obc.arb.state == "TMTC_ACTIVE"


def test_stuck_payload_grant_is_revoked_and_tm_resumes(tmp_path):
    cfg = C.load().replace(channel_mode="exclusive", grant_idle_s=2.0)
    ch = Chain(cfg, tmp_path)
    _capture(ch)
    assert ch.run_until(lambda: ch.obc.arb.state == "PAYLOAD_GRANTED", 20)
    ch.crash_payload()                                         # holds the channel and goes silent
    assert ch.run_until(lambda: ch.obc.arb.counters["revokes"] == 1, 10)
    n = len(ch.ground.tm)
    ch.run(2.0)
    assert len(ch.ground.tm) > n and any("revoked" in e["text"] for e in ch.ground.events)


def test_total_loss_is_unrecoverable_and_reported_cleanly(tmp_path):
    cfg = C.load().replace(max_nak_rounds=4, transfer_timeout_s=20.0, eof_timeout_s=0.5)
    ch = Chain(cfg, tmp_path, file_faults=LinkModel(loss=1.0, seed=1))
    _capture(ch)
    assert ch.run_until(lambda: bool(ch.payload.up.transfers) and ch.payload.up.state == "IDLE", 60)
    t = ch.payload.up.transfers[-1]
    assert t["state"] == "FAILED" and t["reason"]
    assert ch.run_until(lambda: any("FAILED" in e["text"] for e in ch.ground.events), 2)   # error event reaches ground
    assert ch.obc.arb.state == "TMTC_ACTIVE" and not ch.ground.images
    n = len(ch.ground.tm)
    ch.run(2.0)
    assert len(ch.ground.tm) > n                                          # TM continues


def test_corrupted_card_reported(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.payload.up.state = "BLOCKED"                                      # hold the upload while we corrupt the card
    _capture(ch)
    assert ch.run_until(lambda: bool(ch.payload.captures), 10)
    p = next((tmp_path / "payload_sd" / "images").glob("*.png"))
    p.write_bytes(p.read_bytes()[:-10])
    ch.payload.up.state = "IDLE"
    ch.run(2.0)
    assert any("cannot be read from the card" in e["text"] for e in ch.ground.events)
    assert not ch.ground.images


@pytest.mark.parametrize("transport", ["tcp", "udp"])
def test_wifi_drop_mid_transfer_localhost(tmp_path, transport):
    obc, ground, payload = _start_sockets(tmp_path, image_transport=transport, chunk_rate_bps=100_000.0)
    try:
        _wait(lambda: len(ground.core.tm) >= 1, 5)
        ground.send_tc("CAPTURE", rel_s=0.5)
        assert _wait(lambda: payload.core.up.state == "SENDING" and payload.core.up.sender.bytes_sent > 50_000, 20)
        if transport == "tcp":
            payload.down_tcp.drop()                          # the image session dies; the client reconnects
        else:
            ground.down_udp.sock.close()                     # ... or the ground's UDP port vanishes ...
            ground.down_udp.stop()
            from payload_chain.common.transport import UdpPort
            ground.down_udp = UdpPort("127.0.0.1", ground.ports["downlink"], ground._on_udp, "ground-dl2")
        payload.bus.drop()                                   # and the OBC bus link drops too
        assert _wait(lambda: bool(ground.core.images), 40), [e["text"] for e in ground.core.events]
        img = ground.core.latest_image()
        card = (tmp_path / "payload_sd" / "images" / img["name"]).read_bytes()
        assert hashlib.sha256(card).hexdigest() == img["sha256"]
    finally:
        payload.stop()
        ground.stop()
        obc.stop()
