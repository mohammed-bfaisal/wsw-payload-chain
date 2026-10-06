"""Twin ports come only from ``config/satsim_endpoints.json`` (made by ``satsim endpoints --write``), never from
code (PLAN_00 Appendix T1). This reader is plain JSON so it works without satsim installed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..common.config import REPO

DEFAULT = REPO / "config" / "satsim_endpoints.json"


class EndpointsMissing(FileNotFoundError):
    pass


def load(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    p = Path(path) if path else DEFAULT
    if not p.exists():
        raise EndpointsMissing(f"{p} missing: run `satsim endpoints --write {p}` (with ..\\wsw-satsim\\src on "
                               "PYTHONPATH)")
    doc = json.loads(p.read_text(encoding="utf-8"))
    return {e["name"]: e for e in doc.get("endpoints", [])}


def endpoint(name: str, path: str | Path | None = None) -> tuple[str, int]:
    e = load(path)[name]
    return str(e["host"]), int(e["port"])
