"""Payload pieces: cameras, memory card, imaging worker state machine, uploader negotiation."""

from __future__ import annotations

import hashlib
import json

import pytest

from payload_chain.common import config as C
from payload_chain.common.clock import VirtualClock
from payload_chain.common.framing import Frame, MsgType
from payload_chain.obc.adcs_source import CsvAdcs, SyntheticAdcs, make_adcs
from payload_chain.payload.camera import FileCamera, SyntheticCamera, make_camera
from payload_chain.payload.imaging_worker import PAUSE, STOP, ImagingWorker
from payload_chain.payload.storage import SdCard
from payload_chain.payload.uploader import Uploader


def test_synthetic_camera_png_is_valid_and_deterministic():
    a, b = SyntheticCamera(), SyntheticCamera()
    ia, ib = a.capture(1.0), b.capture(1.0)
    assert ia.data[:8] == b"\x89PNG\r\n\x1a\n" and ia.data == ib.data and ia.source == "SIMULATED"
    assert a.capture(1.0).data != ia.data                      # next frame differs


def test_file_camera_and_factory(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"\xff\xd8fake\xff\xd9")
    cam = FileCamera(tmp_path / "*.jpg")
    img = cam.capture(0.0)
    assert img.ext == "jpg" and img.source == "FIXTURE"
    assert make_camera({"camera": {"driver": "synthetic"}}).name == "synthetic"
    with pytest.raises(ValueError):
        make_camera({"camera": {"driver": "nope"}})


def test_adcs_sources(tmp_path):
    s = SyntheticAdcs(t0=0.0).sample(10.0)
    assert abs(sum(x * x for x in s.q) - 1.0) < 1e-12 and s.source == "SIMULATED"
    p = tmp_path / "a.csv"
    p.write_text("t,qw,qx,qy,qz,wx_dps,wy_dps,wz_dps\n0,1,0,0,0,0.1,0.2,0.3\n1,0,1,0,0,1,2,3\n")
    c = CsvAdcs(p)
    assert c.sample(100.0).q == [1, 0, 0, 0] and c.sample(100.5).w_dps == [0.1, 0.2, 0.3]
    assert c.sample(101.0).source == "REPLAY"
    assert isinstance(make_adcs({"adcs": {"driver": "synthetic"}}), SyntheticAdcs)


def test_sdcard_save_load_outbox(tmp_path):
    sd = SdCard(tmp_path)
    i = sd.next_id()
    sd.save(i, b"abc", "png", {"x": 1})
    sd.queue(i)
    data, side = sd.load(i)
    assert data == b"abc" and side["sha256"] == hashlib.sha256(b"abc").hexdigest()
    assert SdCard(tmp_path).outbox() == [i] and SdCard(tmp_path).next_id() == i + 1
    (tmp_path / "images" / side["file"]).write_bytes(b"abX")     # card corruption is detected
    with pytest.raises(OSError):
        sd.load(i)


def _worker(tmp_path, timeout=10.0):
    clk = VirtualClock(0.0)
    return ImagingWorker(SyntheticCamera(), SdCard(tmp_path), clk, job_timeout_s=timeout), clk


def test_worker_captures_and_stores_adcs(tmp_path):
    w, clk = _worker(tmp_path)
    adcs = SyntheticAdcs(t0=0.0).sample(0.0).to_dict()
    w.submit({"cmd_number": 1, "adcs": adcs, "t_tag": 0.0, "t_release": 0.0}, clk.now())
    r = w.results.popleft()
    assert r["ok"] and r["image_id"] == 1
    side = json.loads((tmp_path / "images" / "IMG_00001.json").read_text())
    assert side["adcs"] == adcs and side["t_exposure"] == 0.0 and side["adcs_dt_s"] == 0.0


def test_pause_resume_stop(tmp_path):
    w, clk = _worker(tmp_path)
    w.command("PAUSE", 0.0)
    w.submit({"cmd_number": 1}, 0.0)
    assert w.state == PAUSE and not w.results and len(w.jobs) == 1
    w.command("RESUME", 0.0)
    assert w.results.popleft()["ok"]
    w.command("PAUSE", 0.0)
    w.submit({"cmd_number": 2}, 0.0)
    w.command("STOP", 0.0)
    r = w.results.popleft()
    assert w.state == STOP and not r["ok"] and "STOP" in r["reason"]


def test_job_timeout(tmp_path):
    w, clk = _worker(tmp_path, timeout=5.0)
    w.command("PAUSE", 0.0)
    w.submit({"cmd_number": 1}, 0.0)
    clk.advance(6.0)
    w.command("RESUME", 6.0)
    r = w.results.popleft()
    assert not r["ok"] and r["state"] == "TIMEOUT"


def test_uploader_needs_grant_and_releases(tmp_path):
    cfg = C.load().replace(chunk_rate_bps=0)
    sd = SdCard(tmp_path)
    sd.save(1, b"x" * 5000, "png", {})
    up = Uploader(cfg, sd)
    up.enqueue(1)
    out = up.poll(0.0)
    assert [f.type for f in out] == [MsgType.CH_REQUEST] and up.pop_file_frame(0.0) is None   # no grant, no bytes
    up.handle(Frame.of(MsgType.CH_DENY, {"granted": False, "reason": "busy"}), 0.1)
    assert up.state == "REQUESTING" and up.denies == 1
    assert [f.type for f in up.poll(1.2)] == [MsgType.CH_REQUEST]                # retried
    up.handle(Frame.of(MsgType.CH_GRANT, {"granted": True, "grant_id": 7}), 1.3)
    assert up.pop_file_frame(1.3).type == MsgType.FILE_META
    up.handle(Frame.of(MsgType.CH_REVOKE, {"reason": "test"}), 1.4)
    assert up.state == "REQUESTING" and up.pop_file_frame(1.4) is None           # revoked: stop sending
    up.handle(Frame.of(MsgType.CH_GRANT, {"granted": True, "grant_id": 8}), 1.5)
    while up.pop_file_frame(1.5) is not None:
        pass
    up.handle(Frame.of(MsgType.FILE_FIN, {"tid": 1, "status": "OK", "sha256": ""}), 1.6)
    up.pop_file_frame(1.6)                                                     # FIN_ACK
    out = up.poll(1.7)
    assert any(f.type == MsgType.CH_RELEASE and f.json()["grant_id"] == 8 for f in out)
    up.handle(Frame.of(MsgType.CH_RELEASE_ACK, {"released": True}), 1.8)
    assert up.state == "IDLE" and sd.outbox() == [] and up.transfers[-1]["state"] == "DONE"
