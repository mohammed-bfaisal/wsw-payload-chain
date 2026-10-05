"""Provenance on every number (PLAN_00 Appendix T3): which source produced each dataset, and no mixed headlines.

Sources: SIMULATED (our synthetic camera/ADCS or the harness), FIXTURE (committed files), REPLAY (recorded twin
or real data), TWIN (the wsw-satsim twin), REAL (hardware). Each received image carries ``image_source`` and
``adcs.source``; ``dataset_rows`` turns the ground's image records into a table, and ``headline`` refuses to
combine numbers from different sources.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SOURCES = ("SIMULATED", "FIXTURE", "REPLAY", "TWIN", "REAL")
TWIN_SENTENCE = "This result is from the digital twin; it has not been measured on hardware."


class MixedSourcesError(ValueError):
    pass


def label_of(image_source: str, adcs_source: str) -> str:
    """One label for an image + its ADCS record: equal sources keep it; otherwise the weaker one wins."""
    a, b = str(image_source).upper(), str(adcs_source).upper()
    if a == b:
        return a
    order = {s: i for i, s in enumerate(SOURCES)}           # SIMULATED weakest ... REAL strongest
    return min((a, b), key=lambda s: order.get(s, -1))


def dataset_rows(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for im in images:
        adcs = im.get("adcs") or {}
        rows.append({"tid": im.get("tid"), "image_source": im.get("image_source", "?"),
                     "adcs_source": adcs.get("source", "?"),
                     "label": label_of(im.get("image_source", "?"), adcs.get("source", "?")),
                     "sha256_ok": im.get("sha256") == im.get("sha256_sent"),
                     "duration_s": im.get("duration_s"), "adcs_dt_s": im.get("adcs_dt_s")})
    return rows


def load_ground_dir(d: str | Path) -> list[dict[str, Any]]:
    """Image sidecars the ground wrote (``<ground_dir>/*.json``)."""
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(d).glob("*.json"))]


def headline(rows: list[dict[str, Any]], metric: str) -> tuple[str, list[float]]:
    labels = {r["label"] for r in rows}
    if len(labels) != 1:
        raise MixedSourcesError(f"refusing a headline over mixed sources {sorted(labels)}; report them separately")
    label = labels.pop()
    vals = [float(r[metric]) for r in rows if r.get(metric) is not None]
    return label, vals


def markdown(rows: list[dict[str, Any]]) -> str:
    out = ["| image | image source | ADCS source | label | SHA-256 | downlink (s) | ADCS dt (ms) |",
           "|---|---|---|---|---|---|---|"]
    for r in rows:
        dt = "NOT MEASURED" if r["adcs_dt_s"] is None else f"{r['adcs_dt_s'] * 1000:.2f}"
        dur = "NOT MEASURED" if r["duration_s"] is None else f"{r['duration_s']:.2f}"
        out.append(f"| {r['tid']} | {r['image_source']} | {r['adcs_source']} | {r['label']} | "
                   f"{'match' if r['sha256_ok'] else 'MISMATCH'} | {dur} | {dt} |")
    if any(r["label"] == "TWIN" for r in rows):
        out.append("")
        out.append(TWIN_SENTENCE)
    return "\n".join(out)
