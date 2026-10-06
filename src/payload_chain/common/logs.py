"""Logging setup shared by the three processes: one line per record, role and sim/wall time in the prefix."""

from __future__ import annotations

import logging
import sys
from pathlib import Path


def setup(role: str, level: str = "INFO", log_file: str | Path | None = None) -> logging.Logger:
    log = logging.getLogger("payload_chain")
    log.setLevel(level.upper())
    fmt = logging.Formatter(f"%(asctime)s.%(msecs)03d {role:<7} %(levelname)-5s %(name)s: %(message)s", "%H:%M:%S")
    for h in list(log.handlers):
        log.removeHandler(h)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    log.addHandler(sh)
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    return log


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"payload_chain.{name}")
