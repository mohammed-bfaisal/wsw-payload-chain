"""Twin-sensitivity sweep (PLAN_00 Appendix T5) for the E3 headline: image downlink time with TM kept < 2x period.

Link parameters per satsim profile (``link.0``: latency_s, jitter_s, loss) come from satsim's shipped profiles
(nominal, quiet x0.5, harsh x2, worst x4); without satsim, the same scaling is applied locally to satsim's WifiLink
defaults and labelled ``local-scaling``. Each case runs the in-process chain (SIMULATED transport, TWIN-derived
link numbers) with the image path's loss/latency/jitter from the profile, TM over the same latency/jitter, at
5 Hz telemetry, for several seeds.

Hyperparameters (chunk size, NAK timeout) are chosen by the WORST case over all profiles and seeds, never by the
nominal profile alone; ``mismatch`` reports what tuning on nominal costs on the worst profile.
"""

from __future__ import annotations

import itertools
import statistics
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .common import config as C
from .harness import Chain, LinkModel

PROFILES = ("nominal", "quiet", "harsh", "worst")
SCALE = {"nominal": 1.0, "quiet": 0.5, "harsh": 2.0, "worst": 4.0}
WIFI_DEFAULT = {"latency_s": 0.025, "jitter_s": 0.010, "loss": 0.01}     # satsim WifiLink defaults
GRID = {"chunk_size": (512, 1024, 2048), "nak_timeout_s": (0.3, 0.6, 1.2)}
TM_HZ = 5.0


def profile_link(profile: str) -> tuple[dict[str, float], str]:
    try:
        from satsim import profiles

        params = dict(profiles.load(profile)["link.0"].params)
        return {k: float(params[k]) for k in ("latency_s", "jitter_s", "loss")}, "satsim-profile"
    except ImportError:
        s = SCALE[profile]
        return {k: v * s for k, v in WIFI_DEFAULT.items()}, "local-scaling"


@dataclass
class Case:
    profile: str
    basis: str
    seed: int
    chunk_size: int
    nak_timeout_s: float
    latency_s: float
    jitter_s: float
    loss: float
    transfer_s: float
    tm_gap_during_s: float
    nak_rounds: int
    sha_ok: bool

    @property
    def tm_ok(self) -> bool:
        return self.tm_gap_during_s < 2.0 / TM_HZ


def run_case(profile: str, seed: int, chunk_size: int, nak_timeout_s: float,
             link_override: dict[str, float] | None = None) -> Case:
    link, basis = (link_override, "measured") if link_override is not None else profile_link(profile)
    cfg = C.load().replace(chunk_size=chunk_size, nak_timeout_s=nak_timeout_s, tm_rate_hz=TM_HZ,
                           chunk_rate_bps=150_000.0)
    with tempfile.TemporaryDirectory() as d:
        ff = LinkModel(latency_s=link["latency_s"], jitter_s=link["jitter_s"], loss=link["loss"], seed=seed)
        ch = Chain(cfg, Path(d), file_faults=ff)
        ch.links["down"] = LinkModel(latency_s=link["latency_s"], jitter_s=link["jitter_s"], seed=seed + 100)
        ch.run(1.0)
        ch.tc("CAPTURE", rel_s=0.5)
        ok = ch.run_until(lambda: bool(ch.ground.images) and ch.obc.arb.counters["releases"] >= 1, 120)
        ch.run(0.5)
        hist = ch.obc.arb.history
        t0 = next((h["t"] for h in hist if h["event"] == "grant"), ch.clock.now())
        t1 = next((h["t"] for h in hist if h["event"] == "release"), ch.clock.now())
        arr = [t for t, _, _ in ch.ground.tm_rx]
        gap = max((b - a for a, b in zip(arr, arr[1:], strict=False) if b > t0 and a < t1), default=0.0)
        img = ch.ground.latest_image()
        return Case(profile, basis, seed, chunk_size, nak_timeout_s, link["latency_s"], link["jitter_s"],
                    link["loss"], (img["duration_s"] if img else float("inf")), gap,
                    int(img["nak_rounds"]) if img else -1, bool(ok and img and img["sha256"] == img["sha256_sent"]))


def sweep(profiles: tuple[str, ...] = PROFILES, seeds: tuple[int, ...] = (1, 2, 3),
          grid: dict[str, tuple[Any, ...]] | None = None) -> list[Case]:
    g = grid or GRID
    return [run_case(p, s, cs, nt) for p in profiles for s in seeds
            for cs, nt in itertools.product(g["chunk_size"], g["nak_timeout_s"])]


def _key(c: Case) -> tuple[int, float]:
    return c.chunk_size, c.nak_timeout_s


def choose_worst_case(cases: list[Case]) -> tuple[tuple[int, float], float]:
    """Hyperparameters minimising the worst-case transfer time over all profiles and seeds (all must succeed
    and keep TM < 2x period)."""
    best: tuple[tuple[int, float], float] | None = None
    for k in sorted({_key(c) for c in cases}):
        cs = [c for c in cases if _key(c) == k]
        if not all(c.sha_ok and c.tm_ok for c in cs):
            continue
        worst = max(c.transfer_s for c in cs)
        if best is None or worst < best[1]:
            best = (k, worst)
    if best is None:
        raise RuntimeError("no hyperparameter setting succeeds on every profile")
    return best


def mismatch(cases: list[Case], tune_on: str = "nominal", eval_on: str = "worst") -> dict[str, Any]:
    """Tune on one profile (best median transfer), evaluate on another; report the degradation."""
    def med(k: tuple[int, float], prof: str) -> float:
        return statistics.median(c.transfer_s for c in cases if _key(c) == k and c.profile == prof)

    keys = sorted({_key(c) for c in cases})
    tuned = min(keys, key=lambda k: med(k, tune_on))
    best_eval = min(keys, key=lambda k: med(k, eval_on))
    return {"tuned_on": tune_on, "evaluated_on": eval_on, "tuned_params": tuned, "best_params_for_eval": best_eval,
            "median_s_tuned": med(tuned, eval_on), "median_s_best": med(best_eval, eval_on),
            "degradation": med(tuned, eval_on) / med(best_eval, eval_on)}


def summary(cases: list[Case]) -> list[dict[str, Any]]:
    out = []
    for p in dict.fromkeys(c.profile for c in cases):
        cs = [c for c in cases if c.profile == p]
        t = [c.transfer_s for c in cs]
        out.append({"profile": p, "basis": cs[0].basis, "loss": cs[0].loss, "latency_s": cs[0].latency_s,
                    "median_s": statistics.median(t), "worst_s": max(t), "spread_s": max(t) - min(t),
                    "max_tm_gap_s": max(c.tm_gap_during_s for c in cs), "all_ok": all(c.sha_ok for c in cs)})
    return out


def table(cases: list[Case]) -> str:
    rows = ["| profile | basis | loss | latency | median downlink | worst | spread | max TM gap (5 Hz) | all SHA ok |",
            "|---|---|---|---|---|---|---|---|---|"]
    for s in summary(cases):
        rows.append(f"| {s['profile']} | {s['basis']} | {s['loss']:.3f} | {s['latency_s'] * 1000:.0f} ms | "
                    f"{s['median_s']:.2f} s | {s['worst_s']:.2f} s | {s['spread_s']:.2f} s | "
                    f"{s['max_tm_gap_s']:.3f} s | {s['all_ok']} |")
    return "\n".join(rows)


def cases_json(cases: list[Case]) -> list[dict[str, Any]]:
    return [asdict(c) for c in cases]
