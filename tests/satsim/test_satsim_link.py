"""Against the wsw-satsim twin (skipped with a reason when satsim is not importable).

Private in-process twins only (event clock, ephemeral ports): the shared twin is touched read-only (BNO055
registers) and only if it answers. Results are TWIN-labelled: "This result is from the digital twin; it has not
been measured on hardware."
"""

from __future__ import annotations

import hashlib
import json
import socket

import pytest

from payload_chain.common import config as C
from payload_chain.harness import Chain

pytestmark = pytest.mark.satsim


@pytest.fixture(scope="module")
def ptwin():
    from payload_chain.satsim_io.twin import PrivateTwin

    pt = PrivateTwin()
    yield pt
    pt.close()


@pytest.fixture
def client(ptwin):
    from payload_chain.satsim_io.link import PayloadLinkClient

    c = PayloadLinkClient(*ptwin.link_endpoint).start()
    assert c.wait_connected(5)
    yield c
    c.stop()


def test_link_schema_matches_codec(ptwin, client):
    job = None
    for _ in range(3):                                       # the twin WiFi model may lose a job (~1 %)
        assert ptwin.capture_now()
        job = client.wait_job(4)
        if job:
            break
    assert job is not None and job.jpeg[:2] == b"\xff\xd8" and len(job.adcs.q) == 4
    first = json.loads(client.first_lines[0])
    assert first["image_jpeg_b64"].endswith("base64 chars>")
    assert first["type"] == "capture" and set(first) >= {"id", "t_exposure", "adcs"}
    assert not client.schema_errors and not job.extra, job.extra     # no field we do not know (LINK_SCHEMA.md)
    assert client.request_status()
    for _ in range(50):
        if client.status:
            break
        ptwin.run_for(0.02)
    assert client.status and client.status["type"] == "status" and "handovers" in client.status


def test_chain_with_twin_camera_bit_identical(ptwin, client, tmp_path):
    from payload_chain.satsim_io.sources import TwinLinkCamera

    cam = TwinLinkCamera(client, ptwin.capture_now)
    ch = Chain(C.load(), tmp_path, camera=cam)
    ch.run(0.2)
    ch.tc("CAPTURE", rel_s=2.0)
    assert ch.run_until(lambda: bool(ch.ground.images), 60)
    img = ch.ground.latest_image()
    card = (tmp_path / "payload_sd" / "images" / img["name"]).read_bytes()
    assert img["image_source"] == "TWIN" and img["name"].endswith(".jpg")
    assert img["sha256"] == hashlib.sha256(card).hexdigest()
    assert img["camera"]["twin_adcs"]["source"] == "TWIN" and len(img["camera"]["twin_adcs"]["q"]) == 4


def test_time_tag_on_twin_clock(ptwin, client):
    from payload_chain.obc.scheduler import TimeTagQueue

    q = TimeTagQueue()
    e = q.insert({"op": "CAPTURE"}, {"rel_s": 15.0}, ptwin.now())
    released = []
    while not released and ptwin.now() < e.time_tag + 1.0:
        ptwin.run_for(0.01)
        for r in q.poll(ptwin.now()):
            released.append(r)
            ptwin.capture_now()
    assert released and 0.0 <= released[0].t_released - e.time_tag <= 0.0101
    job = client.wait_job(4)
    assert job is not None or ptwin.srv.lost > 0, "job neither delivered nor counted lost"
    if job is not None:
        assert abs(job.t_exposure - e.time_tag) <= 0.0101   # E3-03 fixed in satsim 7818249 (was one step early)


def test_wifi_roam_reconnects_and_delivers(tmp_path):
    """T8 fault rehearsal: wifi_roam. The twin's WiFi model drops the TCP session at an AP handover; our client
    reconnects and the next capture job still arrives."""
    from payload_chain.satsim_io.link import PayloadLinkClient
    from payload_chain.satsim_io.twin import PrivateTwin

    pt = PrivateTwin(roaming=True)
    pt.srv.link.mode = "periodic"
    pt.srv.link.handover_period_s = 1.0
    pt.srv.link.handover_gap_s = 0.5
    c = PayloadLinkClient(*pt.link_endpoint).start()
    try:
        assert c.wait_connected(5)
        import time
        end = time.monotonic() + 20
        while c.drops == 0 and time.monotonic() < end:
            pt.run_for(0.1)
            time.sleep(0.05)
        assert c.drops >= 1, "no handover happened"
        pt.srv.link.handover_period_s = 1e9                       # stay associated now
        while pt.srv.link.state == "ROAMING":
            pt.run_for(0.1)
        assert c.wait_connected(10)
        time.sleep(0.3)
        got = None
        for _ in range(5):
            pt.capture_now()
            got = c.wait_job(3)
            if got:
                break
        assert got is not None and got.jpeg
    finally:
        c.stop()
        pt.close()


def test_seam_probe_passes_on_private_twin(ptwin):
    from payload_chain import satsim_seam

    r = satsim_seam.probe(ptwin.twin)
    assert r["ok"], r["detail"]
    assert "SHA-256 match" in r["detail"] and "e03 TWIN" in r["detail"]


def _shared_twin_answers() -> bool:
    from payload_chain.satsim_io import endpoints

    try:
        host, port = endpoints.endpoint("bno055_i2c")
        socket.create_connection((host, port), timeout=1).close()
        return True
    except (OSError, KeyError):
        return False


def test_shared_twin_bno055_read_only():
    if not _shared_twin_answers():
        pytest.skip("twin not running (shared twin's bno055_i2c does not answer)")
    from payload_chain.satsim_io.sources import make_adcs

    rec = make_adcs("twin", {}, C.REPO).sample(0.0)
    assert rec.source == "TWIN" and abs(sum(x * x for x in rec.q) - 1.0) < 0.02


def test_cltu_trigger_reaches_twin_and_job_comes_back(ptwin, client):
    """The shim for E3-01: at release our OBC sends an immediate TC(8,1)/2 as a CLTU; the twin's receiver
    executes it and the job arrives on the payload link. Private CLTU server on an ephemeral port."""
    from satsim.links.servers import CltuUplinkServer

    from payload_chain.satsim_io.twin import CltuTrigger

    srv = CltuUplinkServer(ptwin.twin, "127.0.0.1", 0)
    srv.start()
    try:
        trig = CltuTrigger("127.0.0.1", srv.port)
        reply, job = {}, None
        for _ in range(3):                                   # the twin WiFi model may lose a job (~1 %)
            reply = trig()
            job = client.wait_job(4)
            if job:
                break
    finally:
        srv.stop()
    assert reply and job is not None and job.jpeg, reply
