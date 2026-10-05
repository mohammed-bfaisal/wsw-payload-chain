"""Payload computer core: capture on command, store on the card, negotiate the channel, downlink the image.

Transport-free like the OBC core: ``start``, ``handle(frame, src, now)``, ``poll(now)``, ``pop_downlink(now)``.
Frames for the OBC are returned as ``[("obc", frame)]``. Image frames come from ``pop_downlink`` and go to
``downlink_dest``: ``"ground"`` (direct route, the payload's own radio) or ``"obc"`` (via_obc route).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..common import logs
from ..common.clock import Clock
from ..common.config import Config
from ..common.framing import Frame, MsgType
from .camera import Camera
from .imaging_worker import ImagingWorker
from .storage import SdCard
from .uploader import Uploader

log = logs.get("payload")
Out = tuple[str, Frame]


class PayloadCore:
    def __init__(self, cfg: Config, clock: Clock, camera: Camera, sd_dir: str | Path,
                 threaded_worker: bool = False) -> None:
        self.cfg, self.clock = cfg, clock
        self.sd = SdCard(sd_dir)
        self.worker = ImagingWorker(camera, self.sd, clock, threaded=threaded_worker)
        self.up = Uploader(cfg, self.sd)
        self.seq = {"obc": 0, "ground": 0}
        self.t_hb = -1e18
        self.captures: list[dict[str, Any]] = []
        self.downlink_dest = "obc" if cfg.chain.image_route == "via_obc" else "ground"

    def _stamp(self, dest: str, f: Frame, now: float) -> Frame:
        self.seq[dest] = (self.seq[dest] + 1) & 0xFFFFFFFF
        f.seq, f.ts = self.seq[dest], now
        return f

    def start(self, now: float) -> list[Out]:
        pending = self.sd.outbox()
        for i in pending:
            self.up.enqueue(i, resume=True)
        self.worker.start()
        if pending:
            log.info("resuming %d stored image(s) from the card: %s", len(pending), pending)
        return [("obc", self._stamp("obc", Frame.of(MsgType.HEARTBEAT, {"src": "payload", "boot": True,
                                                                       "resume": pending}), now))]

    def stop(self) -> None:
        self.worker.stop()

    def handle(self, f: Frame, src: str, now: float) -> list[Out]:
        if f.type == MsgType.CAPTURE_CMD:
            self.worker.submit(f.json(), now)
        elif f.type == MsgType.PL_CMD:
            self.worker.command(str(f.json()["action"]), now)
        elif f.type in (MsgType.CH_GRANT, MsgType.CH_DENY, MsgType.CH_REVOKE, MsgType.CH_RELEASE_ACK,
                        MsgType.HEARTBEAT, MsgType.FILE_NAK, MsgType.FILE_FIN):
            self.up.handle(f, now)
        return self._collect(now)

    def _collect(self, now: float) -> list[Out]:
        out: list[Out] = []
        while self.worker.results:
            r = self.worker.results.popleft()
            self.captures.append(r)
            out.append(("obc", self._stamp("obc", Frame.of(MsgType.CAPTURE_DONE, r), now)))
            if r.get("ok"):
                self.up.enqueue(int(r["image_id"]))
        return out

    def poll(self, now: float) -> list[Out]:
        out = self._collect(now)
        for f in self.up.poll(now):
            out.append(("obc", self._stamp("obc", f, now)))
        if now - self.t_hb >= 2.0:
            self.t_hb = now
            out.append(("obc", self._stamp("obc", Frame.of(MsgType.HEARTBEAT, {"src": "payload",
                                                                             "imaging": self.worker.state,
                                                                             "uplink": self.up.state}), now)))
        return out

    def pop_downlink(self, now: float) -> Frame | None:
        f = self.up.pop_file_frame(now)
        return None if f is None else self._stamp(self.downlink_dest, f, now)

    def next_wake_in(self, now: float) -> float:
        w = self.up.next_ready_in(now)
        return 0.05 if w is None else min(0.05, w)
