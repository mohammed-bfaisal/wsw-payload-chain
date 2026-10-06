"""Hook for satsim's all-repos check (``satsim scenario run scenarios/all_repos.yaml``):
``payload_chain.satsim_seam.probe(twin) -> {"ok": bool, "detail": str}``. satsim imports it only when present.

What it runs (this repo's real code; nothing mocked):

1. Against the twin it is given: a payload-link service on an ephemeral port (as satsim's own twin-side check
   does), our ``PayloadLinkClient`` as the payload computer, one capture job requested the way TC(8,1)/2 does,
   decoded by our codec; the job's JPEG and ADCS state then go through the whole chain (ground -> OBC -> payload ->
   channel grant -> CFDP-inspired downlink -> ground) in the in-process harness; the ground's SHA-256 must equal
   the twin JPEG's and the ADCS values must arrive unchanged.
2. A private e03 twin (event clock): our OBC time-tag queue on the twin's clock releases "capture at now + 15 s";
   the release error must be within one twin step and the job must carry JPEG + ADCS.
"""

from __future__ import annotations

import hashlib
import tempfile
from typing import Any

STEP_S = 0.01


def _chain_with_job(job: Any) -> str:
    from .common import config as C
    from .harness import Chain
    from .satsim_io.sources import JobsCamera

    class _JobAdcs:
        def sample(self, t: float) -> Any:
            r = job.adcs
            return type(r)(t, list(r.q), list(r.w_dps), r.mode, "TWIN", {"twin_t": r.t})

    with tempfile.TemporaryDirectory() as d:
        ch = Chain(C.load(), d, camera=JobsCamera([job], "TWIN"), adcs=_JobAdcs())
        ch.run(0.2)
        ch.tc("CAPTURE", rel_s=1.0)
        if not ch.run_until(lambda: bool(ch.ground.images), 60):
            raise AssertionError(f"chain did not deliver the twin image: {[e['text'] for e in ch.ground.events]}")
        img = ch.ground.latest_image()
        assert img is not None
        want = hashlib.sha256(job.jpeg).hexdigest()
        if img["sha256"] != want:
            raise AssertionError("ground SHA-256 differs from the twin JPEG")
        if img["adcs"]["q"] != job.adcs.q or img["camera"]["twin_adcs"]["q"] != job.adcs.q:
            raise AssertionError("ADCS values changed on the way to the ground")
        return f"chain SIMULATED: {img['size']} B JPEG to ground, SHA-256 match, ADCS q/w unchanged"


def _given_twin(twin: Any) -> str:
    from satsim.links.servers import PayloadLinkService

    from .satsim_io.link import PayloadLinkClient

    srv = PayloadLinkService(twin, port=0)
    srv.link.mode = "periodic"          # no roaming during the probe: this checks wiring, not the WiFi model
    srv.link.handover_period_s = 1e9
    srv.start()
    client = PayloadLinkClient("127.0.0.1", srv.port, "probe-link").start()
    try:
        if not client.wait_connected(5.0):
            raise AssertionError("could not connect to the payload link")
        job = None
        for _ in range(3):                  # the WiFi model may lose a job (loss ~1 %): ask again
            srv.request_capture()           # what the twin's TC(8,1) function 2 does
            job = client.wait_job(4.0)
            if job is not None:
                break
    finally:
        client.stop()
        srv.stop()
    if job is None:
        raise AssertionError(f"no capture job (schema errors {client.schema_errors[:2]})")
    if job.jpeg is None:
        return f"given twin: job {job.id} has ADCS but no JPEG (no camera in this twin); chain not run"
    return f"given twin: job {job.id} decoded ({len(job.jpeg)} B JPEG, ADCS q+w); {_chain_with_job(job)}"


def _private_e03() -> str:
    from .obc.scheduler import TimeTagQueue
    from .satsim_io.link import PayloadLinkClient
    from .satsim_io.twin import PrivateTwin

    pt = PrivateTwin()
    client = PayloadLinkClient(*pt.link_endpoint, name="probe-e03").start()
    try:
        client.wait_connected(5.0)
        q = TimeTagQueue()
        e = q.insert({"op": "CAPTURE"}, {"rel_s": 15.0}, pt.now())
        released = None
        while released is None and pt.now() < e.time_tag + 2.0:
            pt.run_for(STEP_S)
            for r in q.poll(pt.now()):
                if r.status == "RELEASED":
                    pt.capture_now()
                    released = r
        if released is None or released.t_released is None:
            raise AssertionError("time tag not released")
        job = client.wait_job(4.0)
        for _ in range(2):                  # job lost on the modelled WiFi: capture again (reported in detail)
            if job is not None:
                break
            pt.capture_now()
            job = client.wait_job(4.0)
    finally:
        client.stop()
        pt.close()
    err = released.t_released - released.time_tag
    if not 0.0 <= err <= STEP_S + 1e-6:
        raise AssertionError(f"release error {err * 1000:.1f} ms")
    if job is None or job.jpeg is None:
        raise AssertionError(f"no capture job with JPEG after release (link lost {pt.srv.lost})")
    return (f"e03 TWIN: now+15 s released {err * 1000:.1f} ms after tag (step {STEP_S * 1000:.0f} ms), "
            f"job t_exposure {job.t_exposure:.2f} (tag {released.time_tag:.2f}), JPEG {len(job.jpeg)} B + ADCS")


def probe(twin: Any) -> dict[str, Any]:
    try:
        a = _given_twin(twin)
        b = _private_e03()
    except Exception as e:  # noqa: BLE001 - the hook reports, satsim decides the row
        return {"ok": False, "detail": f"{type(e).__name__}: {e}"[:300]}
    return {"ok": True, "detail": f"{a}; {b}"[:600]}
