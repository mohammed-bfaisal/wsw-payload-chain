"""Uploader: negotiates the WiFi channel with the OBC, then sends the stored image to the ground.

States (challenge steps 4-6)::

    IDLE --image queued--> REQUESTING (CH_REQUEST, retried every request_retry_s; CH_DENY keeps retrying)
    REQUESTING --CH_GRANT--> SENDING (file frames, paced by a token bucket; heartbeat to the OBC every 1 s)
    SENDING --FIN OK / FAILED--> RELEASING (CH_RELEASE, retried) --CH_RELEASE_ACK--> IDLE
    SENDING --CH_REVOKE or OBC reboot--> REQUESTING (the transfer is kept and resumes from the gaps)

A payload restart rebuilds the queue from the memory card's outbox and resumes each transfer with META + EOF
only; the ground's NAK then names the missing ranges.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from ..common import logs
from ..common.config import Config
from ..common.filexfer import FileInfo, Sender
from ..common.framing import Frame, MsgType
from ..common.mux import TokenBucket
from .storage import SdCard

log = logs.get("payload.uploader")


class Uploader:
    def __init__(self, cfg: Config, sd: SdCard) -> None:
        self.cfg, self.sd = cfg, sd
        ch = cfg.chain
        self.bucket = TokenBucket(ch.chunk_rate_bps, ch.chunk_burst_bytes)
        self.queue: deque[tuple[int, bool]] = deque()
        self.state = "IDLE"
        self.sender: Sender | None = None
        self.image_id: int | None = None
        self.grant_id: int | None = None
        self.t_req = -1e18
        self.t_rel = -1e18
        self.t_hb = -1e18
        self.result = ""
        self.transfers: list[dict[str, Any]] = []
        self.denies = 0
        self.revokes = 0

    def enqueue(self, image_id: int, resume: bool = False) -> None:
        if all(i != image_id for i, _ in self.queue) and image_id != self.image_id:
            self.queue.append((image_id, resume))

    # ------------------------------------------------------------- periodic
    def poll(self, now: float) -> list[Frame]:
        out: list[Frame] = []
        ch = self.cfg.chain
        if self.state == "IDLE" and self.queue:
            image_id, resume = self.queue.popleft()
            try:
                data, side = self.sd.load(image_id)
            except OSError as e:
                self._record(image_id, "FAILED", f"memory card: {e}", now)
                out.append(self._event(f"image {image_id} cannot be read from the card: {e}", "error"))
                return out
            info = {k: side.get(k) for k in ("cmd_number", "t_tag", "t_release", "t_exposure", "adcs", "adcs_dt_s",
                                             "camera", "image_source", "adcs_source")}
            self.sender = Sender(FileInfo(image_id, side["file"], data, ch.chunk_size, info), now,
                                 ch.eof_timeout_s, ch.max_nak_rounds, ch.transfer_timeout_s, resume=resume)
            self.image_id = image_id
            self.state = "REQUESTING"
            self.t_req = -1e18
        if self.state == "REQUESTING" and now - self.t_req >= ch.request_retry_s:
            self.t_req = now
            out.append(Frame.of(MsgType.CH_REQUEST, {"holder": "payload", "tid": self.image_id,
                                                     "size": self.sender.fi.size if self.sender else 0}))
        if self.state == "SENDING" and self.sender is not None:
            self.sender.poll(now)
            if now - self.t_hb >= 1.0:
                self.t_hb = now
                out.append(Frame.of(MsgType.HEARTBEAT, {"src": "payload", "tid": self.image_id,
                                                        "sent": self.sender.bytes_sent}))
            if self.sender.done and not self.sender.has_frame():
                ok = self.sender.state == "DONE"
                self.result = "OK" if ok else self.sender.reason
                assert self.image_id is not None
                self._record(self.image_id, self.sender.state, self.sender.reason, now)
                self.sd.mark_sent(self.image_id)          # FAILED is reported and not retried forever
                if not ok:
                    out.append(self._event(f"image {self.image_id} downlink FAILED: {self.sender.reason}", "error"))
                self.state = "RELEASING"
                self.t_rel = -1e18
        if self.state == "RELEASING" and now - self.t_rel >= ch.request_retry_s:
            self.t_rel = now
            out.append(Frame.of(MsgType.CH_RELEASE, {"holder": "payload", "grant_id": self.grant_id,
                                                     "tid": self.image_id, "result": self.result}))
        return out

    def pop_file_frame(self, now: float) -> Frame | None:
        """Next file frame for the ground, only while the channel is granted and the bucket allows it."""
        s = self.sender
        if self.state not in ("SENDING", "RELEASING") or s is None or not s.has_frame():
            return None
        if not self.bucket.allow(s.peek_size(), now):
            return None
        return s.next_frame(now)

    def next_ready_in(self, now: float) -> float | None:
        s = self.sender
        if self.state != "SENDING" or s is None or not s.has_frame():
            return None
        return self.bucket.wait_time(s.peek_size(), now)

    # ------------------------------------------------------------- inputs
    def handle(self, f: Frame, now: float) -> list[Frame]:
        d = f.json() if f.type != MsgType.FILE_DATA else {}
        if f.type == MsgType.CH_GRANT and self.state == "REQUESTING":
            self.state, self.grant_id = "SENDING", d.get("grant_id")
            self.t_hb = now
            log.info("channel granted (grant %s): sending image %s", self.grant_id, self.image_id)
        elif f.type == MsgType.CH_DENY and self.state == "REQUESTING":
            self.denies += 1
        elif f.type == MsgType.CH_REVOKE and self.state == "SENDING":
            self.revokes += 1
            self.state, self.t_req = "REQUESTING", now           # keep the sender: resume after a new grant
            log.warning("channel revoked: %s", d.get("reason"))
        elif f.type == MsgType.CH_RELEASE_ACK and self.state == "RELEASING":
            self._idle()
        elif f.type == MsgType.HEARTBEAT and d.get("src") == "obc" and d.get("boot"):
            # the OBC (re)booted: any grant we held is gone
            if self.state == "SENDING":
                self.state, self.t_req = "REQUESTING", -1e18
            elif self.state == "RELEASING":
                self._idle()
        elif f.type in (MsgType.FILE_NAK, MsgType.FILE_FIN) and self.sender is not None:
            if int(d.get("tid", -1)) == self.sender.fi.tid:
                self.sender.handle(f, now)
        return []

    def _idle(self) -> None:
        self.state, self.sender, self.image_id, self.grant_id = "IDLE", None, None, None

    def _record(self, image_id: int, state: str, reason: str, now: float) -> None:
        s = self.sender
        self.transfers.append({"tid": image_id, "state": state, "reason": reason, "t_end": now,
                               "t_start": s.t_start if s else now, "bytes": s.fi.size if s else 0,
                               "retransmitted": s.retransmitted if s else 0, "nak_rounds": s.rounds if s else 0})

    @staticmethod
    def _event(text: str, level: str = "info") -> Frame:
        return Frame.of(MsgType.EVENT, {"src": "payload", "level": level, "text": text})
