"""Socket runtime for the three processes. Each wraps its transport-free core with sockets and one tick thread.

    ObcRuntime      listens on obc_tmtc_port (ground) and obc_bus_port (payload)
    PayloadRuntime  connects to the OBC bus; direct image route: TCP client to, or UDP datagrams to, the ground
    GroundRuntime   connects to the OBC TMTC port; listens on ground_downlink_port (TCP or UDP) for images

Ports of 0 mean "any free port" (tests); ``.ports`` reports what was bound. Everything runs with the injected
clock (a ``RealClock`` here; offsets let tests skew a process's clock).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .common import logs
from .common.clock import Clock, RealClock
from .common.config import Config
from .common.framing import Frame
from .common.transport import TcpClient, TcpServer, UdpPort
from .ground.core import GroundCore
from .obc.adcs_source import AdcsSource
from .obc.core import ObcCore
from .payload.camera import Camera
from .payload.core import PayloadCore

log = logs.get("runtime")


class _Ticker:
    def __init__(self, name: str, fn: Callable[[], float]) -> None:
        self.fn = fn
        self.stop_ev = threading.Event()
        self.t = threading.Thread(target=self._loop, name=name, daemon=True)

    def _loop(self) -> None:
        while not self.stop_ev.is_set():
            try:
                wait = self.fn()
            except Exception:  # noqa: BLE001 - keep the process alive; the error is logged
                log.exception("tick failed")
                wait = 0.1
            self.stop_ev.wait(max(0.0005, min(wait, 0.01)))

    def start(self) -> None:
        self.t.start()

    def stop(self) -> None:
        self.stop_ev.set()
        self.t.join(2.0)


class ObcRuntime:
    def __init__(self, cfg: Config, adcs: AdcsSource, state_dir: str | Path, clock: Clock | None = None) -> None:
        self.cfg, self.clock = cfg, clock or RealClock()
        self.core = ObcCore(cfg, self.clock, adcs, state_dir)
        self.lock = threading.RLock()
        ep = cfg.endpoints
        self.tmtc = TcpServer(ep.bind_host, ep.obc_tmtc_port, lambda f: self._on(f, "ground"), "obc-tmtc")
        self.bus = TcpServer(ep.bind_host, ep.obc_bus_port, lambda f: self._on(f, "payload"), "obc-bus")
        self.ports = {"tmtc": self.tmtc.port, "bus": self.bus.port}
        self.ticker = _Ticker("obc-tick", self._tick)

    def start(self) -> ObcRuntime:
        with self.lock:
            self._route(self.core.start(self.clock.now()))
        self.ticker.start()
        log.info("OBC up: tmtc %d, bus %d, mode %s/%s", self.tmtc.port, self.bus.port,
                 self.cfg.chain.channel_mode, self.cfg.chain.image_route)
        return self

    def _route(self, outs: list[tuple[str, Frame]]) -> None:
        for dest, f in outs:
            if dest == "payload":
                self.bus.send(f)

    def _on(self, f: Frame, src: str) -> None:
        with self.lock:
            self._route(self.core.handle(f, src, self.clock.now()))

    def _tick(self) -> float:
        with self.lock:
            now = self.clock.now()
            self._route(self.core.poll(now))
            while (f := self.core.pop_downlink(now)) is not None:
                self.tmtc.send(f)                     # no ground connected: TM is dropped, files recover by NAK
            return self.core.next_wake_in(self.clock.now())

    def stop(self) -> None:
        self.ticker.stop()
        self.tmtc.stop()
        self.bus.stop()


class PayloadRuntime:
    def __init__(self, cfg: Config, camera: Camera, sd_dir: str | Path, clock: Clock | None = None) -> None:
        self.cfg, self.clock = cfg, clock or RealClock()
        self.core = PayloadCore(cfg, self.clock, camera, sd_dir, threaded_worker=True)
        self.lock = threading.RLock()
        ep, ch = cfg.endpoints, cfg.chain
        self.bus = TcpClient(ep.obc_host, ep.obc_bus_port, lambda f: self._on(f, "obc"), "payload-bus")
        self.down_tcp: TcpClient | None = None
        self.down_udp: UdpPort | None = None
        if ch.image_route == "direct":
            if ch.image_transport == "udp":
                self.down_udp = UdpPort(ep.bind_host, 0, lambda f, a: self._on(f, "ground"), "payload-dl")
            else:
                self.down_tcp = TcpClient(ep.ground_host, ep.ground_downlink_port, lambda f: self._on(f, "ground"),
                                          "payload-dl")
        self.ticker = _Ticker("payload-tick", self._tick)
        self._booted = False

    def start(self) -> PayloadRuntime:
        self.bus.wait_connected(5.0)
        with self.lock:
            outs = self.core.start(self.clock.now())
            self._booted = True
            self._route(outs)
        self.ticker.start()
        return self

    def _route(self, outs: list[tuple[str, Frame]]) -> None:
        for dest, f in outs:
            if dest == "obc":
                self.bus.send(f)
            else:
                self._downlink(f)

    def _downlink(self, f: Frame) -> bool:
        if self.down_udp is not None:
            ep = self.cfg.endpoints
            return self.down_udp.send_to(f, (ep.ground_host, ep.ground_downlink_port))
        if self.down_tcp is not None:
            return self.down_tcp.send(f)
        return self.bus.send(f)

    def _on(self, f: Frame, src: str) -> None:
        with self.lock:
            self._route(self.core.handle(f, src, self.clock.now()))

    def _tick(self) -> float:
        with self.lock:
            now = self.clock.now()
            self._route(self.core.poll(now))
            n = 0
            while n < 64 and (f := self.core.pop_downlink(now)) is not None:
                dest = self.core.downlink_dest
                if dest == "obc":
                    self.bus.send(f)
                else:
                    self._downlink(f)                  # a failed send is a lost frame: the NAK round recovers it
                n += 1
            return self.core.next_wake_in(self.clock.now())

    def stop(self) -> None:
        self.ticker.stop()
        self.core.stop()
        self.bus.stop()
        if self.down_tcp is not None:
            self.down_tcp.stop()
        if self.down_udp is not None:
            self.down_udp.stop()


class GroundRuntime:
    def __init__(self, cfg: Config, out_dir: str | Path, clock: Clock | None = None) -> None:
        self.cfg, self.clock = cfg, clock or RealClock()
        self.core = GroundCore(cfg, self.clock, out_dir)
        self.lock = threading.RLock()
        ep, ch = cfg.endpoints, cfg.chain
        self.down_tcp: TcpServer | None = None
        self.down_udp: UdpPort | None = None
        self._udp_peer: tuple[str, int] | None = None
        if ch.image_transport == "udp":
            self.down_udp = UdpPort(ep.bind_host, ep.ground_downlink_port, self._on_udp, "ground-dl")
            dl_port = self.down_udp.port
        else:
            self.down_tcp = TcpServer(ep.bind_host, ep.ground_downlink_port, lambda f: self._on(f, "payload"),
                                      "ground-dl")
            dl_port = self.down_tcp.port
        self.tmtc = TcpClient(ep.obc_host, ep.obc_tmtc_port, lambda f: self._on(f, "obc"), "ground-tmtc")
        self.ports = {"downlink": dl_port}
        self.ticker = _Ticker("ground-tick", self._tick)
        self.on_update: Callable[[], None] | None = None

    def start(self) -> GroundRuntime:
        self.ticker.start()
        return self

    def _on_udp(self, f: Frame, addr: tuple[str, int]) -> None:
        self._udp_peer = addr
        self._on(f, "payload")

    def _route(self, outs: list[tuple[str, Frame]]) -> None:
        for dest, f in outs:
            if dest == "obc":
                self.tmtc.send(f)
            elif self.down_udp is not None and self._udp_peer is not None:
                self.down_udp.send_to(f, self._udp_peer)
            elif self.down_tcp is not None:
                self.down_tcp.send(f)

    def _on(self, f: Frame, src: str) -> None:
        with self.lock:
            self._route(self.core.handle(f, src, self.clock.now()))

    def _tick(self) -> float:
        with self.lock:
            self._route(self.core.poll(self.clock.now()))
        return 0.01

    def send_tc(self, op: str, **args: Any) -> Frame:
        with self.lock:
            f = self.core.tc(op, self.clock.now(), **args)
        if not self.tmtc.send(f):
            raise ConnectionError("OBC TMTC link is down")
        return f

    def stop(self) -> None:
        self.ticker.stop()
        self.tmtc.stop()
        if self.down_tcp is not None:
            self.down_tcp.stop()
        if self.down_udp is not None:
            self.down_udp.stop()
