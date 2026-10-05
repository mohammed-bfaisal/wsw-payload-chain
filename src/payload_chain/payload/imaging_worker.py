# NASA-INSPIRATION:
#   source:   nasa-itc/arducam@d123f50  fsw/cfs/src/cam_child.c::CAM_ChildTask, CAM_state, CAM_publish;
#             fsw/cfs/src/cam_msg.h (CAM_STOP_CC, CAM_PAUSE_CC, CAM_RESUME_CC, CAM_TIMEOUT_CC); fsw/shared/cam_device.c
#   licence:  NOSA-1.3
#   role:     PORTED-IDEA
#   what we took:   the capture runs in a worker that sleeps on a semaphore until a command wakes it; a small
#                   state machine (RUN / PAUSE / STOP / TIMEOUT) is checked before each step; PAUSE holds, STOP
#                   aborts; the image is then published as numbered packets with the total length up front.
#   what we changed and why: Python thread + Event instead of OS_BinSemTake; no SPI/I2C register sequence (the
#                   camera is a pluggable backend); "publish" is our CFDP-inspired transfer (uploader.py) with
#                   offsets and a whole-file CRC instead of a bare packet counter.
#   verified by:    tests/unit/test_payload.py::test_pause_resume_stop, test_job_timeout
"""Imaging worker: woken by a capture command, takes the picture, stores it on the memory card.

``threaded=False`` (tests, harness) runs a job inside ``submit``; ``threaded=True`` (runtime) runs jobs in a
worker thread woken by an Event, like CAM_ChildTask. Results are put in ``results`` (thread-safe deque) and
collected by ``PayloadCore.poll``.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any

from ..common import logs
from ..common.clock import Clock
from .camera import Camera
from .storage import SdCard

log = logs.get("payload.imaging")

IDLE, RUN, PAUSE, STOP, TIMEOUT = "IDLE", "RUN", "PAUSE", "STOP", "TIMEOUT"


class ImagingWorker:
    def __init__(self, camera: Camera, sd: SdCard, clock: Clock, job_timeout_s: float = 10.0,
                 threaded: bool = False) -> None:
        self.camera, self.sd, self.clock = camera, sd, clock
        self.job_timeout_s = job_timeout_s
        self.threaded = threaded
        self.state = IDLE
        self.jobs: deque[dict[str, Any]] = deque()
        self.results: deque[dict[str, Any]] = deque()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._quit = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------- commands
    def submit(self, job: dict[str, Any], now: float) -> None:
        with self._lock:
            self.jobs.append({**job, "t_received": now})
        if self.threaded:
            self._wake.set()
        else:
            self._drain()

    def command(self, action: str, now: float) -> None:
        action = action.upper()
        with self._lock:
            if action == "PAUSE":
                self.state = PAUSE
            elif action == "RESUME":
                if self.state in (PAUSE, STOP, TIMEOUT):
                    self.state = IDLE
            elif action in ("STOP", "TIMEOUT"):
                self.state = STOP if action == "STOP" else TIMEOUT
                dropped = list(self.jobs)
                self.jobs.clear()
                for j in dropped:
                    self.results.append({"ok": False, "cmd_number": j.get("cmd_number"), "state": self.state,
                                         "reason": f"{action} command: job dropped"})
            else:
                raise ValueError(f"unknown imaging command {action}")
        log.info("imaging worker -> %s", self.state)
        if action == "RESUME":
            if self.threaded:
                self._wake.set()
            else:
                self._drain()

    # ------------------------------------------------------------- work
    def _drain(self) -> None:
        while True:
            with self._lock:
                if self.state in (PAUSE, STOP, TIMEOUT) or not self.jobs:
                    return
                job = self.jobs.popleft()
                self.state = RUN
            try:
                res = self._run(job)
            except Exception as e:  # noqa: BLE001 - a camera failure is reported, never crashes the payload
                log.exception("capture failed")
                res = {"ok": False, "cmd_number": job.get("cmd_number"), "state": "ERROR", "reason": repr(e)}
            with self._lock:
                if self.state == RUN:
                    self.state = IDLE
                self.results.append(res)

    def _run(self, job: dict[str, Any]) -> dict[str, Any]:
        now = self.clock.now()
        if now - float(job["t_received"]) > self.job_timeout_s:
            return {"ok": False, "cmd_number": job.get("cmd_number"), "state": TIMEOUT,
                    "reason": f"job waited {now - float(job['t_received']):.1f} s > {self.job_timeout_s:.0f} s"}
        t_exp = self.clock.now()                         # exposure start (payload clock)
        img = self.camera.capture(t_exp)
        t_end = self.clock.now()
        image_id = self.sd.next_id()
        adcs = job.get("adcs") or {}
        side = {"cmd_number": job.get("cmd_number"), "t_tag": job.get("t_tag"), "t_release": job.get("t_release"),
                "t_received": job["t_received"], "t_exposure": t_exp, "t_capture_end": t_end, "adcs": adcs,
                "adcs_dt_s": (t_exp - float(adcs["t"])) if "t" in adcs else None,
                "camera": img.meta, "image_source": img.source, "ext": img.ext,
                "adcs_source": adcs.get("source", "?")}
        self.sd.save(image_id, img.data, img.ext, side)
        self.sd.queue(image_id)
        log.info("image %d stored (%d bytes, %s), exposure %.3f", image_id, len(img.data), img.source, t_exp)
        return {"ok": True, "image_id": image_id, "size": len(img.data), **{k: side[k] for k in (
            "cmd_number", "t_tag", "t_release", "t_exposure", "adcs_dt_s", "image_source")}}

    # ------------------------------------------------------------- thread
    def start(self) -> None:
        if not self.threaded or self._thread is not None:
            return

        def loop() -> None:
            while not self._quit.is_set():
                self._wake.wait(0.5)
                self._wake.clear()
                self._drain()

        self._thread = threading.Thread(target=loop, name="imaging-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._quit.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(2.0)
