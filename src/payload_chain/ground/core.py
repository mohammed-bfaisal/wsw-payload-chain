"""Ground segment core: command uplink, telemetry store, image receiver, display state.

Transport-free: ``tc(op, now, **args)`` returns the TC frame to send to the OBC; ``handle(frame, src, now)``
takes frames from ``"obc"`` (TMTC link) or ``"payload"`` (direct image link) and returns replies
``[(dest, frame)]``; ``poll(now)`` runs the receivers' NAK timers.

Clock offset: every frame carries the sender's clock; ``obc_offset_s`` (OBC clock minus ground clock, minimum
over recent telemetry, i.e. the least-delayed sample) lets the operator give an *absolute* OBC time tag even
when the two clocks disagree (``abs_tag_for``).
"""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any

from ..common import logs
from ..common.clock import Clock
from ..common.config import Config
from ..common.filexfer import Receiver, tid_of
from ..common.framing import Frame, MsgType

log = logs.get("ground")
Out = tuple[str, Frame]
FILE_IN = {MsgType.FILE_META, MsgType.FILE_DATA, MsgType.FILE_EOF, MsgType.FILE_FIN_ACK}


class GroundCore:
    def __init__(self, cfg: Config, clock: Clock, out_dir: str | Path | None = None) -> None:
        self.cfg, self.clock = cfg, clock
        self.out_dir = Path(out_dir) if out_dir else None
        self.seq = 0
        self.tm: deque[dict[str, Any]] = deque(maxlen=3000)
        self.tm_rx: list[tuple[float, int, float]] = []          # (ground rx time, hk n, OBC time) for gap stats
        self.acks: deque[dict[str, Any]] = deque(maxlen=300)
        self.events: deque[dict[str, Any]] = deque(maxlen=300)
        self.receivers: dict[int, Receiver] = {}
        self.routes: dict[int, str] = {}
        self.images: list[dict[str, Any]] = []
        self.failed: list[dict[str, Any]] = []
        self._offsets: deque[float] = deque(maxlen=50)
        self.link_errors = 0

    # ------------------------------------------------------------- uplink
    def tc(self, op: str, now: float, **args: Any) -> Frame:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return Frame.of(MsgType.TC, {"op": op, **args}, self.seq, now)

    @property
    def obc_offset_s(self) -> float | None:
        return min(self._offsets) if self._offsets else None

    def abs_tag_for(self, ground_time: float) -> float:
        """Absolute OBC time tag for a ground-clock instant (uses the estimated clock offset)."""
        off = self.obc_offset_s
        if off is None:
            raise RuntimeError("no telemetry yet: OBC clock offset unknown (use a relative tag)")
        return ground_time + off

    # ------------------------------------------------------------- inputs
    def handle(self, f: Frame, src: str, now: float) -> list[Out]:
        if f.type == MsgType.TM_HK:
            hk = f.json()
            hk["t_rx"] = now
            self.tm.append(hk)
            self.tm_rx.append((now, int(hk.get("n", 0)), f.ts))
            self._offsets.append(f.ts - now)
            return []
        if f.type == MsgType.TC_ACK:
            a = f.json()
            a["t_rx"] = now
            self.acks.append(a)
            return []
        if f.type == MsgType.EVENT:
            e = f.json()
            e["t_rx"] = now
            self.events.append(e)
            return []
        if f.type in FILE_IN:
            return self._file(f, src, now)
        return []

    def _file(self, f: Frame, src: str, now: float) -> list[Out]:
        try:
            tid = tid_of(f)
        except (ValueError, KeyError):
            self.link_errors += 1
            return []
        if f.type == MsgType.FILE_FIN_ACK:
            return []
        r = self.receivers.get(tid)
        if r is not None and r.done and f.type == MsgType.FILE_META and r.meta is not None \
                and f.json().get("sha256") != r.meta.get("sha256"):
            r = None                                    # same id, different file (card was reset): new transfer
        if r is None:
            ch = self.cfg.chain
            r = Receiver(tid, now, ch.nak_timeout_s, ch.max_nak_rounds, ch.transfer_timeout_s)
            self.receivers[tid] = r
        self.routes[tid] = src
        was_done = r.done
        replies = r.handle(f, now)
        if r.done and not was_done:
            self._finished(r, now)
        return [(src, g) for g in replies]

    def poll(self, now: float) -> list[Out]:
        out: list[Out] = []
        for tid, r in list(self.receivers.items()):
            was_done = r.done
            for g in r.poll(now):
                out.append((self.routes.get(tid, "payload"), g))
            if r.done and not was_done:
                self._finished(r, now)
        return out

    def _finished(self, r: Receiver, now: float) -> None:
        meta = r.meta or {}
        info = dict(meta.get("info") or {})
        rec = {"tid": r.tid, "state": r.state, "reason": r.reason, "name": meta.get("name"), "size": meta.get("size"),
               "sha256": r.sha256, "sha256_sent": meta.get("sha256"), "t_complete": now, "t_start": r.t_start,
               "duration_s": now - r.t_start, "nak_rounds": r.rounds, "duplicates": r.duplicates, **info}
        if r.state != "COMPLETE":
            self.failed.append(rec)
            self.events.append({"t": now, "src": "ground", "level": "error",
                                "text": f"image {r.tid} FAILED: {r.reason}"})
            log.error("image %d failed: %s", r.tid, r.reason)
            return
        if self.out_dir is not None and r.data is not None:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            p = self.out_dir / str(meta.get("name", f"IMG_{r.tid:05d}.bin"))
            p.write_bytes(r.data)
            p.with_suffix(".json").write_text(json.dumps(rec, indent=1, default=str), encoding="utf-8")
            rec["path"] = str(p)
        rec["data"] = r.data
        self.images.append(rec)
        self.events.append({"t": now, "src": "ground", "level": "info",
                            "text": f"image {r.tid} received, {meta.get('size')} bytes, sha256 ok"})
        log.info("image %d complete (%s bytes) in %.2f s", r.tid, meta.get("size"), now - r.t_start)

    # ------------------------------------------------------------- stats
    def tm_gaps(self, t0: float | None = None, t1: float | None = None) -> list[float]:
        ts = [t for t, _, _ in self.tm_rx if (t0 is None or t >= t0) and (t1 is None or t <= t1)]
        return [b - a for a, b in zip(ts, ts[1:], strict=False)]

    def latest_image(self) -> dict[str, Any] | None:
        return self.images[-1] if self.images else None
