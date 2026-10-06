"""Camera and ADCS backends backed by the satsim twin (TWIN) or by a recorded twin dataset (REPLAY).

Camera drivers (``config/site.yaml`` ``camera.driver``):
  twin    ``camera.twin_mode: link`` (default) - the twin is the spacecraft: at capture we send TC(8,1)/2 to its
          ``cltu_uplink`` and receive the capture job (JPEG + ADCS at exposure) on ``payload_link``, exactly the
          interface the payload computer has on the real link; ``mjpeg`` - read-only frames from ``camera_mjpeg``
          through satsim's HAL (``satsim_client.kit.connect("camera")``); ``schedule`` - the tag is sent to the
          twin as PUS (11,4) and its onboard schedule releases the capture (E3-01, satsim d520265; attach
          ``TwinScheduleCamera.on_tag`` to ``ObcCore.tag_listeners`` in the same process).
  replay  frames from the committed golden dataset (``fixtures/golden_e03``), no satsim needed.
ADCS drivers (``adcs.driver``):
  twin    the twin's BNO055 through satsim's HAL (register reads only: quaternion + gyro); on hardware day the same
          code reads the real BNO055 with ``driver: real`` in the HAL site config.
  replay  the ADCS records of the golden dataset.
All ports come from ``config/satsim_endpoints.json``.
"""

from __future__ import annotations

import json
import struct
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..obc.adcs_source import AdcsRecord
from ..payload.camera import CapturedImage
from . import endpoints
from .link import CaptureJob, PayloadLinkClient

BNO055_ADDR = 0x28
REG_GYR = 0x14           # 6 bytes, int16 LE, 16 LSB per deg/s (default units)
REG_QUA = 0x20           # 8 bytes, int16 LE, w x y z, 2^14 LSB per unit
REG_OPR_MODE = 0x3D


def job_image(job: CaptureJob, source: str) -> CapturedImage:
    if job.jpeg is None:
        raise RuntimeError(f"capture job {job.id} has no JPEG (twin built without a camera?)")
    return CapturedImage(job.jpeg, "jpg", source, {"backend": f"satsim-{source.lower()}", "twin_job_id": job.id,
                                                   "t_exposure_twin": job.t_exposure,
                                                   "twin_adcs": job.adcs.to_dict(), **job.camera})


class TwinLinkCamera:
    """The payload computer's view of the twin: trigger a capture, receive the job on the payload link."""

    name = "twin-link"

    def __init__(self, client: PayloadLinkClient, trigger: Callable[[], Any], timeout_s: float = 4.0,
                 attempts: int = 3) -> None:
        self.client, self.trigger, self.timeout_s, self.attempts = client, trigger, timeout_s, attempts
        self.last_id: int | None = None
        self.retries = 0

    def capture(self, t: float) -> CapturedImage:
        """Trigger and wait; the WiFi model can lose a job (no request-again message exists), so a capture that
        does not arrive within ``timeout_s`` is triggered again, at most ``attempts`` times."""
        for n in range(self.attempts):
            self.trigger()
            job = self.client.wait_job(self.timeout_s, self.last_id)
            if job is not None:
                self.last_id = job.id
                self.retries += n
                return job_image(job, "TWIN")
        raise TimeoutError(f"no capture job on the payload link after {self.attempts} triggers x "
                           f"{self.timeout_s:.0f} s (drops {self.client.drops}, "
                           f"schema errors {self.client.schema_errors[-1:]})")


class TwinScheduleCamera:
    """Time tags held by the twin's OWN onboard schedule (E3-01, satsim d520265).

    Attach ``on_tag`` to ``ObcCore.tag_listeners``: when our OBC accepts (or reschedules) a time-tagged capture,
    the same tag is sent to the twin as PUS (11,4)[TC(8,1)/2, release] on ``cltu_uplink``; the twin releases the
    capture itself and the job (JPEG + ADCS at exposure) arrives on ``payload_link``. At our own release
    ``capture(t)`` only waits for the job whose ``t_exposure`` matches the tag (within ``match_s``) - no immediate
    trigger, so the exposure time is the twin's schedule's, not our OBC's.

    ``to_twin(t)`` maps our clock to twin time (identity when the chain runs on ``TwinClock``). The twin has no
    (11,x) delete, so a CANCEL or RESCHEDULE leaves the old twin entry in place: its job arrives and is discarded
    here (counted in ``discarded``). If the matching job is lost (the WiFi model loses ~1 %; there is no
    request-again message) the camera falls back to an immediate TC(8,1)/2 and says so in the image metadata
    (``time_tag_holder: "fallback-immediate"``)."""

    name = "twin-schedule"

    def __init__(self, client: PayloadLinkClient, tagger: Any, to_twin: Callable[[float], float] | None = None,
                 trigger: Callable[[], Any] | None = None, timeout_s: float = 4.0, match_s: float = 0.05) -> None:
        self.client, self.tagger, self.trigger = client, tagger, trigger
        self.to_twin = to_twin or (lambda t: t)
        self.timeout_s, self.match_s = timeout_s, match_s
        self.expected: dict[int, float] = {}            # cmd_number -> twin release time
        self.replies: list[dict[str, Any]] = []
        self.discarded = 0
        self.fallbacks = 0

    def on_tag(self, kind: str, e: Any, now: float) -> None:
        if kind == "cancel" or e.status != "PENDING":
            self.expected.pop(e.cmd_number, None)
            return
        rel = float(self.to_twin(e.time_tag))
        reply = self.tagger.schedule(rel)
        self.replies.append({"cmd_number": e.cmd_number, "release_twin": rel, **reply})
        if not reply.get("ok"):
            raise RuntimeError(f"twin refused the (11,4) CLTU: {reply.get('stage')} {reply.get('detail')}")
        self.expected[e.cmd_number] = rel

    def capture(self, t: float) -> CapturedImage:
        want = float(self.to_twin(t))
        end = time.monotonic() + self.timeout_s
        while (left := end - time.monotonic()) > 0:
            job = self.client.wait_job(left)
            if job is None:
                break
            if abs(job.t_exposure - want) <= self.match_s:
                for k, v in list(self.expected.items()):
                    if abs(v - job.t_exposure) <= self.match_s:
                        del self.expected[k]
                img = job_image(job, "TWIN")
                img.meta.update(time_tag_holder="twin-onboard-schedule", t_release_twin=want)
                return img
            self.discarded += 1                           # a cancelled / rescheduled twin entry, or a stale job
        if self.trigger is None:
            raise TimeoutError(f"no capture job with t_exposure {want:.3f} on the payload link")
        self.fallbacks += 1
        img = TwinLinkCamera(self.client, self.trigger, self.timeout_s).capture(t)
        img.meta.update(time_tag_holder="fallback-immediate")
        return img


class JobsCamera:
    """Frames from a list of capture jobs (golden dataset replay, or jobs handed over by the seam probe)."""

    name = "jobs"

    def __init__(self, jobs: list[CaptureJob], source: str = "REPLAY") -> None:
        if not jobs:
            raise ValueError("no capture jobs")
        self.jobs, self.source, self.n = jobs, source, 0

    def capture(self, t: float) -> CapturedImage:
        job = self.jobs[self.n % len(self.jobs)]
        self.n += 1
        return job_image(job, self.source)


class HalMjpegCamera:
    """satsim HAL camera (read-only MJPEG stream from the twin; ``real`` driver on hardware day)."""

    name = "hal-mjpeg"

    def __init__(self, dev: Any) -> None:
        self.dev = dev

    def capture(self, t: float) -> CapturedImage:
        import cv2

        fr = self.dev.read()
        ok, jpg = cv2.imencode(".jpg", fr.image, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        src = str(fr.prov.source).upper()
        return CapturedImage(jpg.tobytes(), "jpg", src, {"backend": self.name, "t_sensor": fr.prov.t_sensor,
                                                         "width": fr.width, "height": fr.height})


class Bno055Adcs:
    """ADCS state from a BNO055 (twin or real) through satsim's HAL bus: quaternion + gyro registers only."""

    def __init__(self, dev: Any, source: str = "TWIN") -> None:
        self.dev, self.source = dev, source

    def sample(self, t: float) -> AdcsRecord:
        bus, addr = self.dev.bus, getattr(self.dev, "addr", BNO055_ADDR)
        qr = bytes(bus.read_i2c_block_data(addr, REG_QUA, 8))
        gr = bytes(bus.read_i2c_block_data(addr, REG_GYR, 6))
        q = [v / 16384.0 for v in struct.unpack("<4h", qr)]
        w = [v / 16.0 for v in struct.unpack("<3h", gr)]
        mode = bus.read_byte_data(addr, REG_OPR_MODE) & 0x0F
        return AdcsRecord(t, q, w, f"bno055_mode_{mode}", self.source)


class ReplayAdcs:
    """ADCS records of a recorded dataset, cycled, re-stamped with the OBC time (REPLAY)."""

    def __init__(self, jobs: list[CaptureJob]) -> None:
        self.recs, self.n = [j.adcs for j in jobs], 0

    def sample(self, t: float) -> AdcsRecord:
        r = self.recs[self.n % len(self.recs)]
        self.n += 1
        return AdcsRecord(t, list(r.q), list(r.w_dps), r.mode, "REPLAY", {"recorded_t": r.t})


# ------------------------------------------------------------------ golden dataset
def load_jobs(folder: str | Path) -> tuple[list[CaptureJob], dict[str, Any]]:
    d = Path(folder)
    jobs = []
    for line in (d / "jobs.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        jpeg = (d / rec.pop("jpeg_file")).read_bytes()
        job = CaptureJob.from_json({**rec, "image_jpeg_b64": None})
        job.jpeg = jpeg
        jobs.append(job)
    meta = json.loads((d / "dataset.json").read_text(encoding="utf-8"))
    return jobs, meta


# ------------------------------------------------------------------ factories
def _hal_site(kind: str, ep_name: str) -> dict[str, Any]:
    host, port = endpoints.endpoint(ep_name)
    if kind == "imu":
        return {"devices": {"imu": {"driver": "twin", "twin": {"bus": "tcp", "host": host, "port": port},
                                    "addresses": [BNO055_ADDR, 0x29], "mode": "NDOF"}}}
    return {"devices": {"camera": {"driver": "twin", "twin": {"host": host, "port": port}}}}


def make_camera(driver: str, cfg: dict[str, Any], root: Path) -> Any:
    if driver == "replay":
        jobs, _ = load_jobs(root / str(cfg.get("replay_dir", "fixtures/golden_e03")))
        return JobsCamera(jobs, "REPLAY")
    from .twin import CltuTrigger, need_satsim

    need_satsim()
    if cfg.get("twin_mode", "link") == "mjpeg":
        from satsim_client import kit

        dev = kit.connect("camera", site_config=_hal_site("camera", "camera_mjpeg"))
        dev.open()
        dev.start()                 # a stream reader: nothing is written to the twin
        return HalMjpegCamera(dev)
    client = PayloadLinkClient(*endpoints.endpoint("payload_link")).start()
    client.wait_connected(5.0)
    trigger = CltuTrigger(*endpoints.endpoint("cltu_uplink"))
    if cfg.get("twin_mode") == "schedule":         # E3-01: the twin's onboard schedule holds the tag (11,4)
        from .twin import CltuTimeTag

        return TwinScheduleCamera(client, CltuTimeTag(*endpoints.endpoint("cltu_uplink")), trigger=trigger)
    return TwinLinkCamera(client, trigger)


def make_adcs(driver: str, cfg: dict[str, Any], root: Path) -> Any:
    if driver == "replay":
        jobs, _ = load_jobs(root / str(cfg.get("replay_dir", "fixtures/golden_e03")))
        return ReplayAdcs(jobs)
    from .twin import need_satsim

    need_satsim()
    from satsim_client import kit

    dev = kit.connect("imu", site_config=_hal_site("imu", "bno055_i2c"))
    dev.open()                      # reads chip id + revision only; nothing is written to the shared twin
    return Bno055Adcs(dev, "TWIN")
