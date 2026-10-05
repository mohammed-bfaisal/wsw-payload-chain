"""Time-tag queue (the OBC's absolute-time command store): insert, cancel, reschedule, release, persist.

Transport-free: ``poll(now)`` returns the entries released or skipped at ``now``; ``next_due_in(now)`` says how
long the runtime may sleep (it chunks that wait at ``max_cmd_pend_s`` using ``time_tag.wait_chunk``). The queue is
saved to ``obc_state_dir/ats.json`` on every change so an OBC restart keeps it; on reload, ``begin_ats`` marks
entries whose time passed while the OBC was down as SKIPPED (reported, never silently dropped).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..common import logs
from .time_tag import AtsEntry, Decision, begin_ats, release_decision, resolve_tag

log = logs.get("obc.scheduler")


class TimeTagQueue:
    def __init__(self, state_dir: str | Path | None = None, capacity: int = 64) -> None:
        self.entries: list[AtsEntry] = []
        self.done: list[AtsEntry] = []
        self.capacity = capacity
        self.path = Path(state_dir) / "ats.json" if state_dir else None
        self._next_number = 1

    # ------------------------------------------------------------- persistence
    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"next": self._next_number, "entries": [e.to_dict() for e in self.entries]}),
                       encoding="utf-8")
        tmp.replace(self.path)

    def load(self, now: float) -> list[AtsEntry]:
        """Reload after a restart; returns the entries SKIPPED because their time passed (SC_BeginAts)."""
        if self.path is None or not self.path.exists():
            return []
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        self._next_number = int(doc.get("next", 1))
        kept, skipped = begin_ats([AtsEntry.from_dict(d) for d in doc.get("entries", [])], now)
        self.entries = sorted(kept, key=lambda e: e.time_tag)
        self.done.extend(skipped)
        self.save()
        return skipped

    # ------------------------------------------------------------- operations
    def new_number(self) -> int:
        n = self._next_number
        self._next_number += 1
        return n

    def insert(self, command: dict[str, Any], tag_spec: dict[str, Any], now: float, cmd_number: int | None = None,
               force: bool = False, timeout_s: float = 0.0) -> AtsEntry:
        """Insert; a tag already in the past is SKIPPED at once (SC_BeginAts rule) and returned with that status."""
        tag = resolve_tag(tag_spec, now)
        n = cmd_number if cmd_number is not None else self.new_number()
        if cmd_number is not None:
            self._next_number = max(self._next_number, cmd_number + 1)
        if any(e.cmd_number == n for e in self.entries):
            raise ValueError(f"command number {n} already scheduled")
        if len(self.entries) >= self.capacity:
            raise ValueError("time-tag queue full")
        e = AtsEntry(n, tag, dict(command), force, timeout_s, t_inserted=now)
        if release_decision(now, e) == Decision.SKIP:
            e.status, e.note = "SKIPPED", f"time tag {tag:.3f} is in the past (now {now:.3f})"
            self.done.append(e)
            return e
        self.entries.append(e)
        self.entries.sort(key=lambda x: x.time_tag)
        self.save()
        return e

    def cancel(self, cmd_number: int) -> AtsEntry:
        e = self._take(cmd_number)
        e.status = "CANCELLED"
        self.done.append(e)
        self.save()
        return e

    def reschedule(self, cmd_number: int, tag_spec: dict[str, Any], now: float) -> AtsEntry:
        e = self._find(cmd_number)
        new = resolve_tag(tag_spec, now)
        e.history.append({"old_tag": e.time_tag, "new_tag": new, "at": now})
        e.time_tag = new
        if release_decision(now, e) == Decision.SKIP:
            self._take(cmd_number)
            e.status, e.note = "SKIPPED", f"rescheduled into the past ({new:.3f} < {now:.3f})"
            self.done.append(e)
        self.entries.sort(key=lambda x: x.time_tag)
        self.save()
        return e

    def _find(self, n: int) -> AtsEntry:
        for e in self.entries:
            if e.cmd_number == n:
                return e
        raise KeyError(f"no pending command {n}")

    def _take(self, n: int) -> AtsEntry:
        e = self._find(n)
        self.entries.remove(e)
        return e

    def next_due_in(self, now: float) -> float | None:
        return None if not self.entries else max(0.0, self.entries[0].time_tag - now)

    def poll(self, now: float) -> list[AtsEntry]:
        out: list[AtsEntry] = []
        changed = False
        while self.entries:
            e = self.entries[0]
            d = release_decision(now, e)
            if d == Decision.WAIT:
                break
            self.entries.pop(0)
            if d == Decision.SEND:
                e.status, e.t_released = "RELEASED", now
            else:
                e.status, e.note = "SKIPPED", f"late by {now - e.time_tag:.3f} s"
                log.warning("command %d skipped: %s", e.cmd_number, e.note)
            self.done.append(e)
            out.append(e)
            changed = True
        if changed:
            self.save()
        return out

    def summary(self, now: float) -> list[dict[str, Any]]:
        return [{"cmd_number": e.cmd_number, "time_tag": e.time_tag, "in_s": round(e.time_tag - now, 3),
                 "cmd": e.command.get("op", "?")} for e in self.entries]
