"""Telemetry-gap measurement (the E3 bonus: payload data must not interrupt the ADCS/TM stream).

For each configuration and TM rate: run a capture + image downlink and measure, on the ground, the largest
inter-arrival gap of TM_HK frames BEFORE, DURING and AFTER the transfer. The transfer window is the OBC's grant ->
release interval. A gap "during" is any gap between consecutive TM arrivals whose interval overlaps the window.
Target (dual modes): max gap during < 2 x nominal period.

SIMULATED rows use the in-process harness with a shared 250 kB/s air channel (the OBC and the payload take turns
on it); LOCALHOST rows use the real socket runtimes on this machine (no airtime contention on loopback).
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .common import config as C
from .harness import Chain

AIR_BPS = 250_000.0
CONFIGS: dict[str, dict[str, Any]] = {
    "exclusive (challenge steps 4-6)": {"channel_mode": "exclusive", "image_route": "direct",
                                        "chunk_rate_bps": 150_000.0},
    "dual, via OBC, FIFO, no pacing (baseline)": {"channel_mode": "dual", "image_route": "via_obc",
                                                  "chunk_rate_bps": 0.0, "_fifo": True},
    "dual, via OBC, priority mux + bucket": {"channel_mode": "dual", "image_route": "via_obc",
                                             "chunk_rate_bps": 150_000.0},
    "dual, direct, payload bucket": {"channel_mode": "dual", "image_route": "direct", "chunk_rate_bps": 150_000.0},
}


@dataclass
class GapRow:
    label: str
    config: str
    rate_hz: float
    period_s: float
    before_s: float
    during_s: float
    after_s: float
    transfer_s: float
    sha_ok: bool
    target_met: bool | None          # None: no target for this configuration (exclusive mode pauses TM)

    def ratio(self) -> float:
        return self.during_s / self.period_s


def window_gaps(arrivals: list[float], t0: float, t1: float, t_start: float, t_end: float) -> tuple[float, ...]:
    """Max gap before [t_start, t0), during (overlapping [t0, t1]), after (t1, t_end]."""
    before = during = after = 0.0
    for a, b in zip(arrivals, arrivals[1:], strict=False):
        g = b - a
        if b < t_start or a > t_end:
            continue
        if b <= t0:
            before = max(before, g)
        elif a >= t1:
            after = max(after, g)
        else:
            during = max(during, g)
    return before, during, after


def simulated(rate_hz: float, name: str, workdir: Path, settle_s: float = 4.0) -> GapRow:
    over = dict(CONFIGS[name])
    fifo = bool(over.pop("_fifo", False))
    cfg = C.load().replace(tm_rate_hz=rate_hz, **over)
    ch = Chain(cfg, workdir, air_bps=AIR_BPS, fifo_mux=fifo)
    ch.run(settle_s)
    t_start = ch.clock.now()
    ch.tc("CAPTURE", rel_s=1.0)
    ok = ch.run_until(lambda: ch.obc.arb.counters["releases"] >= 1 and bool(ch.ground.images), 120)
    ch.run(settle_s + 2.0 / rate_hz)
    hist = ch.obc.arb.history
    t0 = next(h["t"] for h in hist if h["event"] == "grant")
    t1 = next(h["t"] for h in hist if h["event"] == "release")
    arrivals = [t for t, _, _ in ch.ground.tm_rx]
    b, d, a = window_gaps(arrivals, t0, t1, t_start - settle_s + 1.0, ch.clock.now())
    img = ch.ground.latest_image()
    sha_ok = bool(ok and img and img["sha256"] == img["sha256_sent"])
    period = 1.0 / rate_hz
    target = None if over["channel_mode"] == "exclusive" or fifo else d < 2 * period
    return GapRow("SIMULATED", name, rate_hz, period, b, d, a, t1 - t0, sha_ok, target)


def localhost(rate_hz: float, mode: str, workdir: Path, chunk_rate_bps: float = 100_000.0,
              settle_s: float = 3.0) -> GapRow:
    from .obc.adcs_source import SyntheticAdcs
    from .payload.camera import SyntheticCamera
    from .runtime import GroundRuntime, ObcRuntime, PayloadRuntime

    cfg = C.load().replace(obc_tmtc_port=0, obc_bus_port=0, ground_downlink_port=0, tm_rate_hz=rate_hz,
                           channel_mode=mode, chunk_rate_bps=chunk_rate_bps)
    obc = ObcRuntime(cfg, SyntheticAdcs(), workdir / "obc").start()
    cfg = cfg.replace(obc_tmtc_port=obc.ports["tmtc"], obc_bus_port=obc.ports["bus"])
    ground = GroundRuntime(cfg, workdir / "g").start()
    cfg = cfg.replace(ground_downlink_port=ground.ports["downlink"])
    payload = PayloadRuntime(cfg, SyntheticCamera(), workdir / "sd").start()
    try:
        ground.tmtc.wait_connected(5)
        t_start = ground.clock.now()
        time.sleep(settle_s)
        ground.send_tc("CAPTURE", rel_s=0.5)
        end = time.monotonic() + 60
        while time.monotonic() < end and not (ground.core.images and obc.core.arb.counters["releases"]):
            time.sleep(0.02)
        time.sleep(settle_s + 2.0 / rate_hz)
        with obc.lock:
            hist = list(obc.core.arb.history)
        with ground.lock:
            arrivals = [t for t, _, _ in ground.core.tm_rx]
            img = ground.core.latest_image()
        t0 = next(h["t"] for h in hist if h["event"] == "grant")
        t1 = next(h["t"] for h in hist if h["event"] == "release")
        b, d, a = window_gaps(arrivals, t0, t1, t_start + 1.0, ground.clock.now())
        period = 1.0 / rate_hz
        sha_ok = bool(img and img["sha256"] == img["sha256_sent"])
        target = None if mode == "exclusive" else d < 2 * period
        return GapRow("LOCALHOST", f"{mode}, direct, payload bucket", rate_hz, period, b, d, a, t1 - t0, sha_ok,
                      target)
    finally:
        payload.stop()
        ground.stop()
        obc.stop()


def table(rows: list[GapRow]) -> str:
    out = ["| label | configuration | TM rate | period | max gap before | max gap DURING | max gap after | "
           "during/period | transfer | SHA-256 | target < 2x period |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        tgt = "n/a (TM paused by design)" if r.target_met is None and r.config.startswith("exclusive") else \
            "n/a (baseline)" if r.target_met is None else ("MET" if r.target_met else "MISSED")
        out.append(f"| {r.label} | {r.config} | {r.rate_hz:g} Hz | {r.period_s:.3f} s | {r.before_s:.3f} s | "
                   f"{r.during_s:.3f} s | {r.after_s:.3f} s | {r.ratio():.2f} | {r.transfer_s:.2f} s | "
                   f"{'match' if r.sha_ok else 'FAIL'} | {tgt} |")
    return "\n".join(out)


def run_simulated(rates: tuple[float, ...] = (1.0, 2.0, 5.0)) -> list[GapRow]:
    rows = []
    for name in CONFIGS:
        for hz in rates:
            with tempfile.TemporaryDirectory() as d:
                rows.append(simulated(hz, name, Path(d)))
    return rows


def run_localhost(rates: tuple[float, ...] = (1.0, 2.0, 5.0)) -> list[GapRow]:
    rows = []
    for mode in ("exclusive", "dual"):
        for hz in rates:
            with tempfile.TemporaryDirectory() as d:
                rows.append(localhost(hz, mode, Path(d)))
    return rows


def rows_json(rows: list[GapRow]) -> list[dict[str, Any]]:
    return [{**asdict(r), "ratio": r.ratio()} for r in rows]
