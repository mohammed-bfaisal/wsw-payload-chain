"""Twin vs real (PLAN_00 Appendix T6): compare the ground's image sidecars from a twin run and a real run.

    python scripts/twin_vs_real.py <twin_dir> <real_dir>

Each directory holds the ground's ``*.json`` image sidecars (``runtime/ground_rx`` of a run). Prints
``quantity | twin | real | ratio | verdict`` with NOT MEASURED where a side has no data.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

QUANTITIES = {
    "release error (ms)": lambda s: _ms(s, "t_release", "t_tag"),
    "exposure start - tag (ms)": lambda s: _ms(s, "t_exposure", "t_tag"),
    "ADCS sample -> exposure (ms)": lambda s: None if s.get("adcs_dt_s") is None else 1000 * s["adcs_dt_s"],
    "downlink duration (s)": lambda s: s.get("duration_s"),
    "NAK rounds": lambda s: s.get("nak_rounds"),
    "image size (kB)": lambda s: None if s.get("size") is None else s["size"] / 1000,
    "SHA-256 match (fraction)": lambda s: 1.0 if s.get("sha256") and s.get("sha256") == s.get("sha256_sent") else 0.0,
}


def _ms(s: dict[str, Any], a: str, b: str) -> float | None:
    return None if s.get(a) is None or s.get(b) is None else 1000 * (float(s[a]) - float(s[b]))


def load(d: str | Path) -> list[dict[str, Any]]:
    p = Path(d)
    files = [p] if p.is_file() else sorted(p.glob("*.json"))
    out = []
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        out.extend(doc if isinstance(doc, list) else [doc])
    return out


def median(rows: list[dict[str, Any]], fn: Any) -> float | None:
    vals = [v for v in (fn(r) for r in rows) if v is not None]
    return statistics.median(vals) if vals else None


def table(twin: list[dict[str, Any]], real: list[dict[str, Any]]) -> str:
    lines = ["| quantity | twin | real | ratio | verdict |", "|---|---|---|---|---|"]
    for name, fn in QUANTITIES.items():
        t, r = median(twin, fn), median(real, fn)
        ts = "NOT MEASURED" if t is None else f"{t:.3g}"
        rs = "NOT MEASURED" if r is None else f"{r:.3g}"
        if t is None or r is None:
            ratio, verdict = "NOT MEASURED", "NOT MEASURED"
        elif t == 0:
            ratio, verdict = "-", "same" if r == 0 else "differs"
        else:
            q = r / t
            ratio = f"{q:.2f}"
            verdict = "similar" if 0.5 <= q <= 2.0 else "differs: re-tune (HARDWARE_DAY section 6)"
        lines.append(f"| {name} | {ts} | {rs} | {ratio} | {verdict} |")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    twin = load(argv[0]) if Path(argv[0]).exists() else []
    real = load(argv[1]) if Path(argv[1]).exists() else []
    print(f"twin: {len(twin)} image(s) from {argv[0]}; real: {len(real)} image(s) from {argv[1]}")
    print(table(twin, real))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
