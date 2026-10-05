# NASA-INSPIRATION:
#   source:   nasa/fprime@55f597d  Svc/ComQueue/ComQueue.cpp::ComQueue (priority-sorted queue table)
#   licence:  Apache-2.0
#   role:     PORTED-IDEA
#   what we took:   several queues with a configured priority; the sender always drains the highest-priority
#                   non-empty queue first, one bounded message at a time.
#   what we changed and why: Python, two classes only (telemetry above image chunks), plus a token bucket that
#                   caps image bytes so housekeeping keeps its cadence on a shared radio (the E3 bonus).
#   verified by:    tests/unit/test_mux.py, tests/perf/test_tm_gap.py
"""Priority multiplexer for one shared downlink: telemetry strictly above image chunks.

* strict priority: a queued TM frame is always sent before any queued chunk;
* bounded chunk size (``chain.chunk_size``) bounds how long a TM frame can wait behind a chunk already on the
  wire (one chunk's serialisation time);
* a token bucket (``chunk_rate_bps``, ``chunk_burst_bytes``) paces image bytes so the channel keeps headroom.

``fifo=True`` turns the mux into a plain first-in-first-out queue: the baseline the perf test compares against.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

PRIO_TM = 0
PRIO_CTRL = 1
PRIO_FILE = 2


class TokenBucket:
    def __init__(self, rate_bps: float, burst_bytes: float) -> None:
        self.rate = float(rate_bps)
        self.burst = float(burst_bytes)
        self.tokens = float(burst_bytes)
        self.t: float | None = None

    def _refill(self, now: float) -> None:
        if self.t is None:
            self.t = now
        self.tokens = min(self.burst, self.tokens + max(0.0, now - self.t) * self.rate)
        self.t = now

    def allow(self, n: int, now: float) -> bool:
        if self.rate <= 0:
            return True
        self._refill(now)
        need = min(float(n), self.burst)       # a frame larger than the burst still goes once the bucket is full
        if self.tokens >= need:
            self.tokens -= n
            return True
        return False

    def wait_time(self, n: int, now: float) -> float:
        if self.rate <= 0:
            return 0.0
        self._refill(now)
        need = min(float(n), self.burst)
        return max(0.0, (need - self.tokens) / self.rate)


@dataclass
class _Q:
    prio: int
    items: deque[tuple[Any, int]] = field(default_factory=deque)
    bucket: TokenBucket | None = None
    maxlen: int = 0
    dropped: int = 0


class PriorityMux:
    """Queue frames by class; ``pop(now)`` returns the next item to put on the wire (or None)."""

    def __init__(self, chunk_rate_bps: float = 0.0, chunk_burst_bytes: int = 8192, fifo: bool = False,
                 tm_maxlen: int = 1000) -> None:
        self.fifo = fifo
        self._seq = 0
        self.queues = {PRIO_TM: _Q(PRIO_TM, maxlen=tm_maxlen), PRIO_CTRL: _Q(PRIO_CTRL),
                       PRIO_FILE: _Q(PRIO_FILE, bucket=TokenBucket(chunk_rate_bps, chunk_burst_bytes)
                                     if chunk_rate_bps > 0 else None)}
        self._fifo: deque[tuple[int, Any, int]] = deque()

    def push(self, prio: int, item: Any, nbytes: int) -> None:
        q = self.queues[prio]
        if self.fifo:
            self._fifo.append((prio, item, nbytes))
            return
        if q.maxlen and len(q.items) >= q.maxlen:
            q.items.popleft()
            q.dropped += 1
        q.items.append((item, nbytes))

    def __len__(self) -> int:
        return len(self._fifo) if self.fifo else sum(len(q.items) for q in self.queues.values())

    def depth(self, prio: int) -> int:
        if self.fifo:
            return sum(1 for p, _, _ in self._fifo if p == prio)
        return len(self.queues[prio].items)

    def pop(self, now: float) -> tuple[int, Any] | None:
        if self.fifo:
            if not self._fifo:
                return None
            prio, item, n = self._fifo[0]
            b = self.queues[prio].bucket
            if b is not None and not b.allow(n, now):
                return None
            self._fifo.popleft()
            return prio, item
        for prio in sorted(self.queues):
            q = self.queues[prio]
            if not q.items:
                continue
            item, n = q.items[0]
            if q.bucket is not None and not q.bucket.allow(n, now):
                continue                        # paced: a lower class may not jump it, but nothing lower exists
            q.items.popleft()
            return prio, item
        return None

    def next_ready_in(self, now: float) -> float | None:
        """Seconds until ``pop`` can return something (0 if now), None if empty."""
        if not len(self):
            return None
        if self.fifo:
            prio, _, n = self._fifo[0]
            b = self.queues[prio].bucket
            return 0.0 if b is None else b.wait_time(n, now)
        best: float | None = None
        for q in self.queues.values():
            if q.items:
                w = 0.0 if q.bucket is None else q.bucket.wait_time(q.items[0][1], now)
                best = w if best is None else min(best, w)
        return best
