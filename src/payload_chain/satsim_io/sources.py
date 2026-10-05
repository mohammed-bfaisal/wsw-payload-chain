"""Placeholder until task 3.7: twin / replay camera and ADCS sources."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def make_camera(driver: str, cfg: dict[str, Any], root: Path) -> Any:
    raise NotImplementedError(f"camera driver {driver!r} arrives with task 3.7")


def make_adcs(driver: str, cfg: dict[str, Any], root: Path) -> Any:
    raise NotImplementedError(f"adcs driver {driver!r} arrives with task 3.7")
