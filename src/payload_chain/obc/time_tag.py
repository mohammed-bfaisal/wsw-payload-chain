# NASA-INSPIRATION:
#   source:   nasa/SCA@0316d36  fsw/src/sca_child.c::SCA_SendCommand, SCA_ChildSleepUntilCommandTime
#   licence:  NOSA-1.3
#   role:     PORTED-IDEA
#   what we took:   the release policy for an absolute-time-tagged command: not forced -> skip if the tag is in
#                   the past, send when due, otherwise sleep; forced -> still send if late by less than the
#                   timeout; long waits are cut into chunks (SCA_MAX_CMD_PEND_DELAY) so a stop request can
#                   interrupt them; after each wait compare the clock with the expected time and log drift.
#   what we changed and why: float seconds instead of whole seconds, so "equal" becomes a lateness tolerance;
#                   threading.Event instead of OS_BinSemTimedWait; 10 s chunk kept (config max_cmd_pend_s).
#   verified by:    tests/unit/test_time_tag.py::test_skip_if_past, test_forced_timeout, test_chunked_wait
# NASA-INSPIRATION:
#   source:   nasa-itc/SC@6154be7  fsw/src/sc_atsrq.c::SC_BeginAts, fsw/tables/sc_ats1.c (ATS entry layout)
#   licence:  Apache-2.0
#   role:     PORTED-IDEA
#   what we took:   an ATS entry is {command number, 32-bit absolute time tag, embedded command}; when an ATS
#                   starts, every entry whose time is earlier than the start time is marked SKIPPED.
#   what we changed and why: entries are JSON dicts; a relative tag ("now + 15 s") is resolved to absolute on
#                   receipt, with the OBC clock, so the queue only ever holds absolute times.
#   verified by:    tests/unit/test_time_tag.py::test_begin_ats_skips_past, test_relative_and_absolute_tags
"""Absolute-time-tagged commands: entry layout, release decision, interruptible chunked wait."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

from ..common import logs
from ..common.clock import Clock, wait_event

log = logs.get("obc.time_tag")

# SCA compares whole seconds, so "now == tag" means "within the same second". With float time the equivalent is
# a lateness window: a non-forced command is still SENT if it is late by at most this much, SKIPPED beyond it.
LATE_TOLERANCE_S = 0.5
DRIFT_TOLERANCE_S = 0.050


class Decision(str, Enum):
    SEND = "SEND"
    SKIP = "SKIP"
    WAIT = "WAIT"


@dataclass
class AtsEntry:
    """SC ATS entry: {cmd number, absolute time tag (OBC clock, s), embedded command}."""

    cmd_number: int
    time_tag: float
    command: dict[str, Any]
    force: bool = False
    timeout_s: float = 0.0
    status: str = "PENDING"            # PENDING | RELEASED | SKIPPED | CANCELLED
    t_inserted: float = 0.0
    t_released: float | None = None
    note: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AtsEntry:
        return cls(**d)


def resolve_tag(spec: dict[str, Any], now: float) -> float:
    """``{"rel_s": 15}`` -> now + 15; ``{"abs_t": T}`` -> T. Exactly one must be given."""
    has_rel, has_abs = "rel_s" in spec, "abs_t" in spec
    if has_rel == has_abs:
        raise ValueError("give exactly one of rel_s (relative) or abs_t (absolute OBC time)")
    return now + float(spec["rel_s"]) if has_rel else float(spec["abs_t"])


def release_decision(now: float, e: AtsEntry, late_tolerance_s: float = LATE_TOLERANCE_S) -> Decision:
    """SCA_SendCommand policy."""
    if not e.force:
        if now > e.time_tag + late_tolerance_s:
            return Decision.SKIP              # "ATS command skipped" (tag in the past)
        if now >= e.time_tag:
            return Decision.SEND
        return Decision.WAIT
    if now > e.time_tag + max(e.timeout_s, late_tolerance_s):
        return Decision.SKIP                  # forced, but timed out
    if now >= e.time_tag:
        return Decision.SEND
    return Decision.WAIT


def begin_ats(entries: list[AtsEntry], start_time: float) -> tuple[list[AtsEntry], list[AtsEntry]]:
    """SC_BeginAts: entries earlier than the start time are SKIPPED; returns (kept, skipped)."""
    kept, skipped = [], []
    for e in entries:
        if e.status != "PENDING":
            continue
        if e.time_tag < start_time and release_decision(start_time, e) == Decision.SKIP:
            e.status, e.note = "SKIPPED", f"time tag {e.time_tag:.3f} earlier than ATS start {start_time:.3f}"
            skipped.append(e)
        else:
            kept.append(e)
    return kept, skipped


def wait_chunk(now: float, time_tag: float, max_pend_s: float) -> float:
    """Length of the next interruptible wait (SCA_ChildSleepUntilCommandTime): at most ``max_pend_s``."""
    return max(0.001, min(time_tag - now, max_pend_s))


def sleep_until(clock: Clock, time_tag: float, stop: threading.Event, max_pend_s: float = 10.0,
                drift_log: list[dict[str, float]] | None = None) -> bool:
    """Wait until ``time_tag`` in chunks of at most ``max_pend_s``; False if ``stop`` was set first.

    After each chunk the clock is compared with the expected wake time; lateness above DRIFT_TOLERANCE_S is
    logged as "time drift" (as SCA does)."""
    while True:
        now = clock.now()
        if now >= time_tag:
            return True
        chunk = wait_chunk(now, time_tag, max_pend_s)
        expected = now + chunk
        if wait_event(clock, stop, chunk):
            return False
        late = clock.now() - expected
        if late > DRIFT_TOLERANCE_S:
            log.info("time drift detected: woke %.3f s late", late)
            if drift_log is not None:
                drift_log.append({"expected": expected, "late_s": late})
