"""Extra CLI tools: ``perf`` (telemetry-gap table), ``sweep`` (T5 twin sensitivity), ``probe`` (satsim seam on a
private twin), ``sources`` (which source produced each received image)."""

from __future__ import annotations

import argparse
import json
from typing import Any


def _perf(a: argparse.Namespace) -> int:
    from . import perf

    rows = perf.run_simulated()
    if a.localhost:
        rows += perf.run_localhost()
    print(perf.table(rows))
    return 0 if all(r.sha_ok for r in rows) else 1


def _sweep(a: argparse.Namespace) -> int:
    from . import sweep as S

    if a.latency is not None:              # hardware day: re-run with measured link numbers
        link = {"latency_s": a.latency, "jitter_s": a.jitter or 0.0, "loss": a.loss or 0.0}
        cases = [S.run_case("measured", s, int(cs), float(nt), link) for s in range(1, a.seeds + 1)
                 for cs in S.GRID["chunk_size"] for nt in S.GRID["nak_timeout_s"]]
    else:
        cases = S.sweep(seeds=tuple(range(1, a.seeds + 1)))
    print(S.table(cases))
    params, worst = S.choose_worst_case(cases)
    print(f"chosen by worst case: chunk_size={params[0]}, nak_timeout_s={params[1]} (worst {worst:.2f} s)")
    return 0


def _probe(a: argparse.Namespace) -> int:
    from . import satsim_seam
    from .satsim_io.twin import PrivateTwin

    pt = PrivateTwin()
    try:
        r = satsim_seam.probe(pt.twin)
    finally:
        pt.close()
    print(json.dumps(r, indent=1))
    return 0 if r["ok"] else 1


def _sources(a: argparse.Namespace) -> int:
    from . import provenance as P

    print(P.markdown(P.dataset_rows(P.load_ground_dir(a.ground_dir))))
    return 0


def register(sub: Any) -> None:
    p = sub.add_parser("perf", help="telemetry gap before/during/after a transfer at 1, 2, 5 Hz")
    p.add_argument("--localhost", action="store_true", help="also measure with real sockets (about 1 min)")
    p.set_defaults(fn=_perf)
    s = sub.add_parser("sweep", help="T5 twin-sensitivity sweep over satsim's link profiles")
    s.add_argument("--seeds", type=int, default=3)
    s.add_argument("--latency", type=float, default=None, help="measured link latency (s): hardware-day re-run")
    s.add_argument("--jitter", type=float, default=None)
    s.add_argument("--loss", type=float, default=None)
    s.set_defaults(fn=_sweep)
    pr = sub.add_parser("probe", help="run the satsim seam probe on a private e03 twin")
    pr.set_defaults(fn=_probe)
    so = sub.add_parser("sources", help="table of image/ADCS sources of the received images")
    so.add_argument("ground_dir", nargs="?", default="runtime/ground_rx")
    so.set_defaults(fn=_sources)
