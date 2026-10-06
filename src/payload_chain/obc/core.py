"""OBC core: TC handling, time-tag queue, ADCS capture at release, channel arbiter, TM streamer, downlink mux.

Transport-free. Drivers (``runtime.ObcRuntime`` with sockets, ``harness.Chain`` in-process) call:

* ``start(now)`` once (reloads the time-tag queue after a restart),
* ``handle(frame, src, now)`` for every frame from ``"ground"`` or ``"payload"``,
* ``poll(now)`` often (time tags, TM, watchdog),
* ``pop_downlink(now)`` to take the next ground-bound frame off the priority mux.

Frames for the payload are returned as ``[("payload", frame), ...]``. Frames for the ground always go through the
mux (TM priority 0 above control 1 above image chunks 2). In ``channel_mode: exclusive`` everything the OBC
itself sends to the ground is held in a backlog while the payload holds the channel (challenge steps 4-6).
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..common import logs
from ..common.clock import Clock
from ..common.config import Config
from ..common.framing import Frame, MsgType
from ..common.mux import PRIO_CTRL, PRIO_FILE, PRIO_TM, PriorityMux
from .adcs_source import AdcsSource
from .arbiter import PAYLOAD_GRANTED, ChannelArbiter
from .scheduler import TimeTagQueue
from .time_tag import AtsEntry

log = logs.get("obc")
Out = tuple[str, Frame]
FILE_TYPES = {MsgType.FILE_META, MsgType.FILE_DATA, MsgType.FILE_EOF, MsgType.FILE_NAK, MsgType.FILE_FIN,
              MsgType.FILE_FIN_ACK}


class ObcCore:
    def __init__(self, cfg: Config, clock: Clock, adcs: AdcsSource, state_dir: str | Path | None = None,
                 fifo_mux: bool = False) -> None:
        self.cfg, self.clock, self.adcs = cfg, clock, adcs
        ch = cfg.chain
        self.state_dir = Path(state_dir) if state_dir else None
        self.sched = TimeTagQueue(self.state_dir)
        self.arb = ChannelArbiter(ch.grant_max_s, ch.grant_idle_s)
        rate = ch.chunk_rate_bps if ch.image_route == "via_obc" else 0.0
        self.mux = PriorityMux(rate, ch.chunk_burst_bytes, fifo=fifo_mux)
        self.tm_period = 1.0 / max(ch.tm_rate_hz, 1e-3)
        self.t_next_tm: float | None = None
        self.backlog: deque[tuple[int, Frame]] = deque(maxlen=ch.hk_backlog)
        self.seq = {"ground": 0, "payload": 0}
        self.hk_n = 0
        self.boot_count = 0
        self.t_boot = 0.0
        self.releases: list[dict[str, Any]] = []
        self.events: deque[dict[str, Any]] = deque(maxlen=200)
        self.payload_seen: float | None = None
        self.stats = {"tc": 0, "tc_rejected": 0, "hk": 0, "hk_deferred": 0, "fwd_file": 0}
        # Called as listener(event, entry, now) for "insert" / "reschedule" / "cancel" of a time-tagged capture.
        # Used by satsim_io.sources.TwinScheduleCamera to mirror the tag into the twin's own onboard schedule
        # (PUS (11,4) on the CLTU uplink, E3-01). A listener failure is reported as an event, never raised.
        self.tag_listeners: list[Callable[[str, AtsEntry, float], None]] = []

    # ------------------------------------------------------------------ helpers
    def _stamp(self, dest: str, f: Frame, now: float) -> Frame:
        self.seq[dest] = (self.seq[dest] + 1) & 0xFFFFFFFF
        f.seq, f.ts = self.seq[dest], now
        return f

    @property
    def tm_paused(self) -> bool:
        return self.cfg.chain.channel_mode == "exclusive" and self.arb.state == PAYLOAD_GRANTED

    def _to_ground(self, f: Frame, now: float, prio: int = PRIO_CTRL) -> None:
        f = self._stamp("ground", f, now)
        if self.tm_paused and prio != PRIO_FILE:
            self.backlog.append((prio, f))
            return
        self.mux.push(prio, f, len(f.body) + 24)

    def _event(self, now: float, text: str, level: str = "info", **kw: Any) -> None:
        rec = {"t": now, "src": "obc", "level": level, "text": text, **kw}
        self.events.append(rec)
        self._to_ground(Frame.of(MsgType.EVENT, rec), now)

    def _tag_event(self, kind: str, e: AtsEntry, now: float) -> None:
        for fn in self.tag_listeners:
            try:
                fn(kind, e, now)
            except Exception as ex:  # noqa: BLE001 - a mirror failure must not stop the OBC's own schedule
                self._event(now, f"time-tag mirror failed: {ex}", level="warn", cmd_number=e.cmd_number)

    def _ack(self, now: float, tc_seq: int, op: str, ok: bool, stage: str, **kw: Any) -> None:
        self._to_ground(Frame.of(MsgType.TC_ACK, {"tc_seq": tc_seq, "op": op, "ok": ok, "stage": stage, **kw}), now)

    def _flush_backlog(self, now: float) -> None:
        n = len(self.backlog)
        while self.backlog:
            prio, f = self.backlog.popleft()
            self.mux.push(prio, f, len(f.body) + 24)
        if n:
            self.stats["hk_deferred"] += n

    # ------------------------------------------------------------------ lifecycle
    def start(self, now: float) -> list[Out]:
        if self.state_dir is not None:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            bp = self.state_dir / "boot.json"
            self.boot_count = (json.loads(bp.read_text())["boot_count"] + 1) if bp.exists() else 1
            bp.write_text(json.dumps({"boot_count": self.boot_count, "t": now}))
        else:
            self.boot_count += 1
        self.t_boot = now
        self.arb.reset(now)
        self.t_next_tm = now
        skipped = self.sched.load(now)
        self._event(now, f"OBC boot {self.boot_count}", boot=self.boot_count,
                    pending=len(self.sched.entries), skipped=len(skipped))
        for e in skipped:
            self._ack(now, 0, "CAPTURE", False, "skipped", cmd_number=e.cmd_number, note=e.note)
        return [("payload", self._stamp("payload", Frame.of(MsgType.HEARTBEAT, {"src": "obc", "boot": self.boot_count,
                                                                              "channel": self.arb.state}), now))]

    # ------------------------------------------------------------------ inputs
    def handle(self, f: Frame, src: str, now: float) -> list[Out]:
        if src == "ground":
            return self._from_ground(f, now)
        return self._from_payload(f, now)

    def _from_ground(self, f: Frame, now: float) -> list[Out]:
        if f.type in FILE_TYPES:                          # NAK / FIN from the ground for a via_obc transfer
            return [("payload", self._stamp("payload", Frame(f.type, f.body), now))]
        if f.type != MsgType.TC:
            return []
        self.stats["tc"] += 1
        try:
            tc = f.json()
            return self._tc(tc, f.seq, now)
        except (ValueError, KeyError, TypeError) as e:
            self.stats["tc_rejected"] += 1
            self._ack(now, f.seq, "?", False, "rejected", reason=str(e))
            return []

    def _tc(self, tc: dict[str, Any], tc_seq: int, now: float) -> list[Out]:
        op = str(tc.get("op", "")).upper()
        out: list[Out] = []
        if op == "CAPTURE":
            spec: dict[str, Any] = {k: tc[k] for k in ("rel_s", "abs_t") if k in tc}
            e = self.sched.insert({"op": "CAPTURE", "params": tc.get("params", {})}, spec, now,
                                  cmd_number=tc.get("cmd_number"), force=bool(tc.get("force", False)),
                                  timeout_s=float(tc.get("timeout_s", self.cfg.chain.time_tag_timeout_s)))
            if e.status == "SKIPPED":
                self._ack(now, tc_seq, op, False, "skipped", cmd_number=e.cmd_number, t_tag=e.time_tag, note=e.note)
            else:
                self._ack(now, tc_seq, op, True, "accepted", cmd_number=e.cmd_number, t_tag=e.time_tag,
                          in_s=round(e.time_tag - now, 3))
                self._tag_event("insert", e, now)
        elif op == "CANCEL":
            e = self.sched.cancel(int(tc["cmd_number"]))
            self._ack(now, tc_seq, op, True, "cancelled", cmd_number=e.cmd_number)
            self._tag_event("cancel", e, now)
        elif op == "RESCHEDULE":
            spec = {k: tc[k] for k in ("rel_s", "abs_t") if k in tc}
            e = self.sched.reschedule(int(tc["cmd_number"]), spec, now)
            self._ack(now, tc_seq, op, e.status != "SKIPPED", "rescheduled" if e.status != "SKIPPED" else "skipped",
                      cmd_number=e.cmd_number, t_tag=e.time_tag, note=e.note)
            self._tag_event("reschedule", e, now)
        elif op == "PING":
            self._ack(now, tc_seq, op, True, "executed", obc_time=now, boot=self.boot_count)
        elif op == "SET_TM_RATE":
            hz = float(tc["hz"])
            if not 0.1 <= hz <= 50:
                raise ValueError("hz must be within 0.1..50")
            self.tm_period = 1.0 / hz
            self._ack(now, tc_seq, op, True, "executed", hz=hz)
        elif op == "PL":
            action = str(tc["action"]).upper()
            if action not in ("PAUSE", "RESUME", "STOP"):
                raise ValueError("PL action must be PAUSE | RESUME | STOP")
            out.append(("payload", self._stamp("payload", Frame.of(MsgType.PL_CMD, {"action": action}), now)))
            self._ack(now, tc_seq, op, True, "forwarded", action=action)
        elif op == "INHIBIT_GRANTS":
            self.arb.inhibited = bool(tc.get("on", True))
            self._ack(now, tc_seq, op, True, "executed", inhibited=self.arb.inhibited)
        elif op == "STATUS":
            self._ack(now, tc_seq, op, True, "executed", schedule=self.sched.summary(now), channel=self.arb.state,
                      counters=self.arb.counters)
        else:
            raise ValueError(f"unknown op {op!r}")
        return out

    def _from_payload(self, f: Frame, now: float) -> list[Out]:
        self.payload_seen = now
        self.arb.seen("payload", now)
        out: list[Out] = []
        if f.type in FILE_TYPES:
            self.stats["fwd_file"] += 1
            self._to_ground(Frame(f.type, f.body), now, PRIO_FILE)
        elif f.type == MsgType.CH_REQUEST:
            d = f.json()
            r = self.arb.request("payload", now)
            if r["granted"]:
                if not r.get("repeat"):
                    self._event(now, f"channel granted to payload (grant {r['grant_id']})", grant_id=r["grant_id"],
                                tid=d.get("tid"))
                out.append(("payload", self._stamp("payload", Frame.of(MsgType.CH_GRANT, r), now)))
            else:
                out.append(("payload", self._stamp("payload", Frame.of(MsgType.CH_DENY, r), now)))
        elif f.type == MsgType.CH_RELEASE:
            d = f.json()
            r = self.arb.release("payload", d.get("grant_id"), now)
            out.append(("payload", self._stamp("payload", Frame.of(MsgType.CH_RELEASE_ACK, r), now)))
            if r["released"]:
                self._flush_backlog(now)
                self._event(now, "channel released; TMTC resumed", grant_id=d.get("grant_id"),
                            result=d.get("result"))
        elif f.type == MsgType.CAPTURE_DONE:
            d = f.json()
            ok = bool(d.pop("ok", False))
            self._ack(now, 0, "CAPTURE", ok, "executed" if ok else "failed", **d)
        elif f.type == MsgType.EVENT:
            d = f.json()
            self.events.append(d)
            self._to_ground(Frame(MsgType.EVENT, f.body), now)
        return out

    # ------------------------------------------------------------------ periodic
    def poll(self, now: float) -> list[Out]:
        out: list[Out] = []
        for e in self.sched.poll(now):
            out += self._release(e, now)
        rev = self.arb.tick(now)
        if rev is not None:
            out.append(("payload", self._stamp("payload", Frame.of(MsgType.CH_REVOKE, rev), now)))
            self._flush_backlog(now)
            self._event(now, f"channel revoked: {rev['reason']}", level="warn", **rev)
        if self.t_next_tm is None:
            self.t_next_tm = now
        if now >= self.t_next_tm:
            self._hk(now)
            self.t_next_tm += self.tm_period
            if self.t_next_tm < now:                          # fell behind (paused process): do not burst
                self.t_next_tm = now + self.tm_period
        return out

    def next_wake_in(self, now: float) -> float:
        cand = [max(0.0, (self.t_next_tm or now) - now)]
        d = self.sched.next_due_in(now)
        if d is not None:
            cand.append(min(d, self.cfg.chain.max_cmd_pend_s))   # SCA: chunk long waits
        return min(cand)

    def _release(self, e: AtsEntry, now: float) -> list[Out]:
        if e.status == "SKIPPED":
            self._ack(now, 0, "CAPTURE", False, "skipped", cmd_number=e.cmd_number, t_tag=e.time_tag, note=e.note)
            return []
        rec = self.adcs.sample(now)                         # ADCS state at the exposure instant
        err = now - e.time_tag
        self.releases.append({"cmd_number": e.cmd_number, "t_tag": e.time_tag, "t_release": now, "err_s": err})
        self._ack(now, 0, "CAPTURE", True, "released", cmd_number=e.cmd_number, t_tag=e.time_tag, t_release=now,
                  err_s=err)
        cmd = {"cmd_number": e.cmd_number, "t_tag": e.time_tag, "t_release": now, "adcs": rec.to_dict(),
               "params": e.command.get("params", {})}
        return [("payload", self._stamp("payload", Frame.of(MsgType.CAPTURE_CMD, cmd), now))]

    def _hk(self, now: float) -> None:
        self.hk_n += 1
        self.stats["hk"] += 1
        rec = self.adcs.sample(now)
        hk = {"n": self.hk_n, "t": now, "adcs": rec.to_dict(), "channel": self.arb.state, "holder": self.arb.holder,
              "sched": len(self.sched.entries), "boot": self.boot_count, "uptime": round(now - self.t_boot, 3),
              "tm_paused": self.tm_paused, "downlink_depth": len(self.mux)}
        self._to_ground(Frame.of(MsgType.TM_HK, hk), now, PRIO_TM)

    def pop_downlink(self, now: float) -> Frame | None:
        r = self.mux.pop(now)
        return None if r is None else r[1]
