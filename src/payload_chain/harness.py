"""Deterministic in-process chain: the three real cores, a virtual clock and modelled links (SIMULATED).

This is the fallback the plan asks for ("run the same flow in-process with fake sockets"): every frame is
encoded and decoded through the real framing, links add latency/jitter/loss/duplication/reordering/outages,
and the downlink to the ground is a shared "air" channel of finite capacity that the OBC and the payload take
turns on (one frame each, like CSMA), so telemetry-vs-image contention is real in the model.

Results from here are labelled SIMULATED.
"""

from __future__ import annotations

import heapq
import random
import shutil
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common.clock import VirtualClock
from .common.config import Config
from .common.framing import Frame, MsgType, decode, encode
from .ground.core import GroundCore
from .obc.adcs_source import AdcsSource, SyntheticAdcs
from .obc.core import ObcCore
from .payload.camera import Camera, SyntheticCamera
from .payload.core import PayloadCore

FILE_TYPES = {MsgType.FILE_META, MsgType.FILE_DATA, MsgType.FILE_EOF, MsgType.FILE_NAK, MsgType.FILE_FIN,
              MsgType.FILE_FIN_ACK}


@dataclass
class LinkModel:
    latency_s: float = 0.002
    jitter_s: float = 0.0
    loss: float = 0.0
    dup: float = 0.0
    reorder: float = 0.0
    reorder_delay_s: float = 0.05
    down: list[tuple[float, float]] = field(default_factory=list)   # outage windows (start, end), ground clock
    seed: int = 1

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)
        self.stats = {"sent": 0, "lost": 0, "dup": 0, "reordered": 0, "outage": 0}

    def is_down(self, t: float) -> bool:
        return any(a <= t < b for a, b in self.down)

    def deliveries(self, t: float) -> list[float]:
        self.stats["sent"] += 1
        if self.is_down(t):
            self.stats["outage"] += 1
            return []
        if self.loss and self.rng.random() < self.loss:
            self.stats["lost"] += 1
            return []
        d = self.latency_s + (abs(self.rng.gauss(0, self.jitter_s)) if self.jitter_s else 0.0)
        if self.reorder and self.rng.random() < self.reorder:
            self.stats["reordered"] += 1
            d += self.reorder_delay_s
        out = [t + d]
        if self.dup and self.rng.random() < self.dup:
            self.stats["dup"] += 1
            out.append(t + d + 0.001)
        return out


class Chain:
    """Ground + OBC + payload cores wired through modelled links."""

    def __init__(self, cfg: Config, workdir: str | Path, *, air_bps: float = 250_000.0, dt: float = 0.001,
                 adcs: AdcsSource | None = None, camera: Camera | None = None, fifo_mux: bool = False,
                 file_faults: LinkModel | None = None, t0: float = 1_000_000.0, obc_skew_s: float = 0.0,
                 payload_skew_s: float = 0.0) -> None:
        self.cfg = cfg
        self.dir = Path(workdir)
        self.clock = VirtualClock(t0)
        self.dt = dt
        self.air_bps = air_bps
        self.fifo_mux = fifo_mux
        self.obc_skew, self.payload_skew = obc_skew_s, payload_skew_s
        self.adcs = adcs or SyntheticAdcs(t0=t0)
        self.camera = camera or SyntheticCamera()
        self.links = {"up": LinkModel(0.003, seed=2), "bus": LinkModel(0.001, seed=3), "down": LinkModel(0.003, seed=4)}
        self.file_faults = file_faults
        self.ground = GroundCore(cfg, self.clock, self.dir / "ground_rx")
        self.obc = self._new_obc()
        self.payload: PayloadCore | None = self._new_payload()
        self._q: list[tuple[float, int, str, str, bytes]] = []
        self._n = 0
        self.air: deque[tuple[str, bytes]] = deque()
        self.air_busy = 0.0
        self.air_waiting: set[str] = set()
        self.air_bytes = 0
        self.payload_up = True
        self.obc_up = True
        self.trace: list[tuple[float, str, str, int]] = []
        self.hooks: list[Callable[[Chain], None]] = []
        now = self.clock.now()
        self._route("obc", self.obc.start(self.obc_now(now)), now)
        self._route("payload", self.payload.start(now), now)

    # ------------------------------------------------------------- construction
    def obc_now(self, t: float) -> float:
        return t + self.obc_skew

    def _new_obc(self) -> ObcCore:
        return ObcCore(self.cfg, self.clock, self.adcs, self.dir / "obc_state", fifo_mux=self.fifo_mux)

    def _new_payload(self) -> PayloadCore:
        return PayloadCore(self.cfg, self.clock, self.camera, self.dir / "payload_sd")

    def crash_payload(self) -> None:
        self.payload_up = False
        self.payload = None

    def restart_payload(self) -> None:
        self.payload = self._new_payload()
        self.payload_up = True
        now = self.clock.now()
        self._route("payload", self.payload.start(now), now)

    def restart_obc(self, down_s: float = 0.0) -> None:
        """OBC reboots: volatile state lost, the time-tag queue and boot count come back from obc_state."""
        self.obc_up = False
        if down_s:
            self.run(down_s)
        self.obc = self._new_obc()
        self.obc_up = True
        now = self.clock.now()
        self._route("obc", self.obc.start(self.obc_now(now)), now)

    def wipe(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    # ------------------------------------------------------------- links
    def _send(self, src: str, dest: str, f: Frame, now: float, link: str) -> None:
        raw = encode(f)
        if self.file_faults is not None and f.type in FILE_TYPES:
            times = self.file_faults.deliveries(now)        # the image path's own fault model
        else:
            times = self.links[link].deliveries(now)
        for t in times:
            self._n += 1
            heapq.heappush(self._q, (t, self._n, dest, src, raw))

    def _route(self, src: str, outs: list[tuple[str, Frame]], now: float) -> None:
        for dest, f in outs:
            if src == "obc" and dest == "payload" or src == "payload" and dest == "obc":
                self._send(src, dest, f, now, "bus")
            elif src == "ground":
                self._send(src, dest, f, now, "up")
            else:
                raise ValueError(f"no route {src}->{dest}")

    def _air(self, now: float) -> None:
        while True:
            for name in ("obc", "payload"):
                if name in self.air_waiting:
                    continue
                f: Frame | None = None
                if name == "obc" and self.obc_up:
                    f = self.obc.pop_downlink(self.obc_now(now))
                elif name == "payload" and self.payload is not None and self.payload.downlink_dest == "ground":
                    f = self.payload.pop_downlink(now)
                if f is not None:
                    self.air.append((name, encode(f)))
                    self.air_waiting.add(name)
            if self.payload is not None and self.payload.downlink_dest == "obc":
                while (pf := self.payload.pop_downlink(now)) is not None:
                    self._send("payload", "obc", pf, now, "bus")
            if not self.air or self.air_busy > now:
                return
            name, raw = self.air.popleft()
            self.air_waiting.discard(name)
            start = self.air_busy if self.air_busy > now - self.dt else now
            self.air_busy = start + len(raw) / self.air_bps
            self.air_bytes += len(raw)
            f = decode(raw)
            model = self.file_faults if self.file_faults is not None and f.type in FILE_TYPES else self.links["down"]
            times = [self.air_busy + (t - now) for t in model.deliveries(now)]
            for t in times:
                self._n += 1
                heapq.heappush(self._q, (t, self._n, "ground", name, raw))

    # ------------------------------------------------------------- stepping
    def step(self) -> None:
        now = self.clock.advance(self.dt)
        while self._q and self._q[0][0] <= now:
            _, _, dest, src, raw = heapq.heappop(self._q)
            f = decode(raw)
            self.trace.append((now, src, dest, int(f.type)))
            if dest == "ground":
                self._route("ground", self.ground.handle(f, src, now), now)
            elif dest == "obc" and self.obc_up:
                self._route("obc", self.obc.handle(f, src, self.obc_now(now)), now)
            elif dest == "payload" and self.payload is not None:
                self._route("payload", self.payload.handle(f, src, now), now)
        if self.obc_up:
            self._route("obc", self.obc.poll(self.obc_now(now)), now)
        if self.payload is not None:
            self._route("payload", self.payload.poll(now), now)
        self._route("ground", self.ground.poll(now), now)
        self._air(now)
        for h in self.hooks:
            h(self)

    def run(self, seconds: float) -> None:
        end = self.clock.now() + seconds
        while self.clock.now() < end - 1e-12:
            self.step()

    def run_until(self, cond: Callable[[], bool], timeout_s: float) -> bool:
        end = self.clock.now() + timeout_s
        while self.clock.now() < end:
            self.step()
            if cond():
                return True
        return False

    # ------------------------------------------------------------- operator
    def tc(self, op: str, **args: Any) -> Frame:
        now = self.clock.now()
        f = self.ground.tc(op, now, **args)
        self._send("ground", "obc", f, now, "up")
        return f

    def acks(self, stage: str | None = None, cmd_number: int | None = None) -> list[dict[str, Any]]:
        return [a for a in self.ground.acks if (stage is None or a.get("stage") == stage)
                and (cmd_number is None or a.get("cmd_number") == cmd_number)]
