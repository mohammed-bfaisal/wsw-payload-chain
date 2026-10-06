"""Repeat the "image at now + N s" measurement with the real clock over localhost sockets (LOCALHOST label).

    python scripts/measure_time_tag.py --trials 5 --ahead 15 --out docs/evidence/time_tag_trials.json

Prints a table: trial | release error (ms) | exposure start - tag (ms) | ADCS sample -> exposure (ms).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from payload_chain.common import config as C  # noqa: E402
from payload_chain.obc.adcs_source import SyntheticAdcs  # noqa: E402
from payload_chain.payload.camera import SyntheticCamera  # noqa: E402
from payload_chain.runtime import GroundRuntime, ObcRuntime, PayloadRuntime  # noqa: E402


def trial(ahead: float, workdir: Path) -> dict[str, float]:
    cfg = C.load().replace(obc_tmtc_port=0, obc_bus_port=0, ground_downlink_port=0)
    obc = ObcRuntime(cfg, SyntheticAdcs(), workdir / "obc").start()
    cfg = cfg.replace(obc_tmtc_port=obc.ports["tmtc"], obc_bus_port=obc.ports["bus"])
    ground = GroundRuntime(cfg, workdir / "g").start()
    cfg = cfg.replace(ground_downlink_port=ground.ports["downlink"])
    payload = PayloadRuntime(cfg, SyntheticCamera(), workdir / "sd").start()
    try:
        ground.tmtc.wait_connected(5)
        time.sleep(0.5)
        ground.send_tc("CAPTURE", rel_s=ahead)
        end = time.monotonic() + ahead + 10
        while not payload.core.captures and time.monotonic() < end:
            time.sleep(0.01)
        rel, cap = obc.core.releases[0], payload.core.captures[0]
        return {"release_err_ms": rel["err_s"] * 1000, "exposure_err_ms": (cap["t_exposure"] - rel["t_tag"]) * 1000,
                "adcs_to_exposure_ms": cap["adcs_dt_s"] * 1000}
    finally:
        payload.stop()
        ground.stop()
        obc.stop()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--ahead", type=float, default=15.0)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    rows = []
    for i in range(a.trials):
        with tempfile.TemporaryDirectory() as d:
            r = trial(a.ahead, Path(d))
        rows.append(r)
        print(f"trial {i + 1}: release {r['release_err_ms']:.2f} ms, exposure-tag {r['exposure_err_ms']:.2f} ms, "
              f"ADCS->exposure {r['adcs_to_exposure_ms']:.2f} ms", flush=True)
    summ = {k: {"median": statistics.median(r[k] for r in rows), "max": max(r[k] for r in rows),
                "min": min(r[k] for r in rows)} for k in rows[0]}
    print("| quantity | median (ms) | min | max |\n|---|---|---|---|")
    for k, v in summ.items():
        print(f"| {k} | {v['median']:.2f} | {v['min']:.2f} | {v['max']:.2f} |")
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps({"label": "LOCALHOST (real clock, one Windows laptop)", "ahead_s": a.ahead,
                                           "trials": rows, "summary": summ}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
