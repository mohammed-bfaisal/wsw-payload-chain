"""ADCS state sources for the OBC: synthetic, CSV replay; the satsim twin/replay sources live in satsim_io.

Every record carries ``source`` (SIMULATED / REPLAY / TWIN / REAL) so a displayed number always says where it
came from (PLAN_00 Appendix T3).
"""

from __future__ import annotations

import bisect
import csv
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class AdcsRecord:
    t: float                               # OBC time of the sample (s)
    q: list[float]                         # attitude quaternion, scalar-first (w, x, y, z), body w.r.t. reference
    w_dps: list[float]                     # body rates, deg/s
    mode: str = "unknown"
    source: str = "SIMULATED"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AdcsRecord:
        return cls(float(d["t"]), [float(x) for x in d["q"]], [float(x) for x in d["w_dps"]],
                   str(d.get("mode", "unknown")), str(d.get("source", "SIMULATED")), dict(d.get("extra", {})))

    def euler_deg(self) -> tuple[float, float, float]:
        """Roll, pitch, yaw (3-2-1) in degrees from the scalar-first quaternion, for the display."""
        w, x, y, z = self.q
        roll = math.degrees(math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y)))
        pitch = math.degrees(math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x)))))
        yaw = math.degrees(math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z)))
        return roll, pitch, yaw


class AdcsSource(Protocol):
    def sample(self, t: float) -> AdcsRecord: ...


class SyntheticAdcs:
    """Deterministic slow tumble about a fixed axis (SIMULATED): q(t) = rotation of rate*t about ``axis``."""

    def __init__(self, rate_dps: float = 1.5, axis: tuple[float, float, float] = (0.2, 0.3, 0.93),
                 t0: float = 0.0) -> None:
        n = math.sqrt(sum(a * a for a in axis))
        self.axis = tuple(a / n for a in axis)
        self.rate, self.t0 = rate_dps, t0

    def sample(self, t: float) -> AdcsRecord:
        ang = math.radians(self.rate * (t - self.t0)) % (2 * math.pi)
        s = math.sin(ang / 2)
        q = [math.cos(ang / 2)] + [a * s for a in self.axis]
        return AdcsRecord(t, q, [self.rate * a for a in self.axis], "synthetic_tumble", "SIMULATED")


class CsvAdcs:
    """Replay of a CSV with columns t, qw, qx, qy, qz, wx_dps, wy_dps, wz_dps (REPLAY).

    Times are relative to the file start and are mapped onto the OBC clock by ``t_base`` (first call)."""

    def __init__(self, path: str | Path, loop: bool = True) -> None:
        rows = list(csv.DictReader(Path(path).read_text(encoding="utf-8").splitlines()))
        if not rows:
            raise ValueError(f"{path}: empty ADCS CSV")
        self.t = [float(r["t"]) for r in rows]
        self.rows = rows
        self.loop = loop
        self.t_base: float | None = None
        self.path = str(path)

    def sample(self, t: float) -> AdcsRecord:
        if self.t_base is None:
            self.t_base = t
        rel = t - self.t_base
        span = self.t[-1] - self.t[0]
        if self.loop and span > 0:
            rel = self.t[0] + (rel % span)
        i = min(max(bisect.bisect_right(self.t, rel) - 1, 0), len(self.rows) - 1)
        r = self.rows[i]
        q = [float(r[k]) for k in ("qw", "qx", "qy", "qz")]
        w = [float(r[k]) for k in ("wx_dps", "wy_dps", "wz_dps")]
        return AdcsRecord(t, q, w, r.get("mode", "replay") or "replay", "REPLAY", {"csv_t": self.t[i]})


def make_adcs(site: dict[str, Any], repo_root: Path | None = None) -> AdcsSource:
    """Build the ADCS source named in ``config/site.yaml`` (``adcs.driver``)."""
    cfg = dict(site.get("adcs", {}) or {})
    drv = str(cfg.get("driver", "synthetic"))
    root = repo_root or Path.cwd()
    if drv == "synthetic":
        return SyntheticAdcs()
    if drv == "csv":
        return CsvAdcs(root / str(cfg.get("csv_path", "fixtures/adcs_replay.csv")))
    if drv in ("mpu6050", "mpu9250"):
        from .mpu9250 import Mpu9250Adcs

        return Mpu9250Adcs(str(cfg.get("serial_port", "COM4")), int(cfg.get("rate_hz", 100)))
    if drv in ("twin", "replay"):
        from ..satsim_io import sources

        src: AdcsSource = sources.make_adcs(drv, cfg, root)
        return src
    raise ValueError(f"unknown adcs driver {drv!r} (synthetic | csv | mpu6050 | mpu9250 | twin | replay)")
