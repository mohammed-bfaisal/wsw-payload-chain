"""Satsim follow-up round: the real twin features that replaced round-1 shims (E3-01, E3-02, E3-03).

Private in-process twins and private CLTU servers on ephemeral ports only; the shared twin is never touched.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("satsim", reason="satsim not installed")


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


@pytest.fixture
def cltu(ptwin):
    from satsim.links.servers import CltuUplinkServer

    srv = CltuUplinkServer(ptwin.twin, "127.0.0.1", 0)
    srv.start()
    yield srv
    srv.stop()


def test_time_tag_app_data_matches_satsim_build_11_4():
    from satsim.links import ccsds, time_tag

    from payload_chain.satsim_io.twin import APID, TC_CAPTURE, time_tag_app_data

    for rel in (15.0, 123.456789, 7.99999):
        inner = ccsds.build_space_packet(APID, 1, TC_CAPTURE, tc=True)
        assert time_tag_app_data(rel, 1)[3:] == time_tag.build_11_4(inner, rel)


def test_11_4_time_tag_released_by_twin_schedule(ptwin, client, cltu):
    """E3-01 acceptance over the socket: (11,4)[TC(8,1)/2, now+15 s] as a CLTU; the twin's own schedule releases
    it; no job before the tag; job t_exposure == tag within one step (E3-03 fixed: was one step early)."""
    from payload_chain.satsim_io.twin import CltuTimeTag

    tag = round(ptwin.now() + 15.0, 2)
    reply = CltuTimeTag("127.0.0.1", cltu.port).schedule(tag)
    assert reply.get("ok"), reply
    while ptwin.now() < tag - 0.05:
        ptwin.run_for(max(0.01, min(0.5, tag - 0.05 - ptwin.now())))
    assert client.wait_job(0.3) is None, "released early"
    while ptwin.now() < tag + 0.5:
        ptwin.run_for(0.01)
    job = client.wait_job(4)
    assert job is not None or ptwin.srv.lost > 0, "job neither delivered nor counted lost"
    if job is not None:
        assert 0.0 <= job.t_exposure - tag + 1e-4 <= 0.0101, (job.t_exposure, tag)


def test_twin_schedule_camera_matches_tag_and_discards_cancelled(ptwin, client, cltu):
    from payload_chain.satsim_io.sources import TwinScheduleCamera
    from payload_chain.satsim_io.twin import CltuTimeTag

    cam = TwinScheduleCamera(client, CltuTimeTag("127.0.0.1", cltu.port), timeout_s=3.0)
    t0 = ptwin.now()
    old = SimpleNamespace(cmd_number=1, time_tag=round(t0 + 2.0, 2), status="PENDING")
    cam.on_tag("insert", old, t0)
    new = SimpleNamespace(cmd_number=1, time_tag=round(t0 + 4.0, 2), status="PENDING")
    cam.on_tag("reschedule", new, t0)                   # the twin keeps the old entry too (no (11,x) delete)
    while ptwin.now() < new.time_tag + 0.5:
        ptwin.run_for(0.05)
    if ptwin.srv.lost:
        pytest.skip("twin WiFi model lost a job in this run")
    img = cam.capture(new.time_tag)
    assert img.meta["time_tag_holder"] == "twin-onboard-schedule"
    assert cam.discarded >= 1


def test_channel_negotiation_and_downlink_dual_keeps_hk(ptwin, client):
    """E3-02: request -> grant, 6 x 500 kB downlink, release; dual mode: HK (3,25) keeps its cadence (MODEL)."""
    from payload_chain.satsim_io.channel import TwinChannel

    ch = TwinChannel(client, mode="dual")
    g = ch.request(3_000_000)
    assert g["type"] == "channel_grant" and g["mode"] == "dual"
    t_start = ptwin.now()
    for _ in range(6):
        ch.downlink(b"\0" * 500_000)
        ptwin.run_for(5.0)
    st = ch.status()
    rel = ch.release()
    assert rel and rel["released"]
    assert len(ch.acks) == 6 and all(a["airtime_s"] > 0 for a in ch.acks)
    hk = st["tm"]
    assert hk["n"] >= 2 and hk["max_delay_s"] is not None and hk["max_delay_s"] < 1.0, hk
    assert ptwin.now() - t_start >= 29.9


def test_channel_survives_roam_by_reconnect_and_rerequest():
    """E3-02 with roaming on: the handover drops the TCP session; the client reconnects, re-requests (the holder's
    repeated request repeats the grant) and re-sends the unacknowledged chunk."""
    from payload_chain.satsim_io.channel import TwinChannel
    from payload_chain.satsim_io.link import PayloadLinkClient
    from payload_chain.satsim_io.twin import PrivateTwin

    pt = PrivateTwin(roaming=True)
    pt.srv.link.mode = "periodic"
    pt.srv.link.handover_period_s = 1.0
    pt.srv.link.handover_gap_s = 0.5
    c = PayloadLinkClient(*pt.link_endpoint).start()
    try:
        assert c.wait_connected(5)
        ch = TwinChannel(c, mode="exclusive", reply_timeout_s=1.0)
        g = ch.request(2_000_000)
        end = time.monotonic() + 20
        while c.drops == 0 and time.monotonic() < end:
            pt.run_for(0.1)
            time.sleep(0.05)
        assert c.drops >= 1, "no handover happened"
        pt.srv.link.handover_period_s = 1e9
        while pt.srv.link.state == "ROAMING":
            pt.run_for(0.1)
        acks = ch.downlink(b"\0" * 1_000_000, chunk=500_000)
        assert len(acks) == 2 and ch.grant_id == g["grant_id"]
        assert ch.release()["released"]
    finally:
        c.stop()
        pt.close()
