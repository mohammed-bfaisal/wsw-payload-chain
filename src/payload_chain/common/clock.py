"""Injected clocks (PLAN_00 Appendix T2).

Every core takes a ``Clock`` instead of calling ``time.time()``. The protocol matches the method names of
``satsim_client.clock`` (``now``, ``sleep``) so a satsim ``EventClock``/``TwinClock`` can be passed in directly.

* ``RealClock``: wall time (``time.time``) plus an optional offset, to test skewed processes.
* ``VirtualClock``: manual time for deterministic single-threaded tests (``sleep`` advances it).
* ``wait_event(clock, event, timeout)``: interruptible wait used by the time-tag release (SCA idea).
"""

from __future__ import annotations

import threading
import time
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, dt: float) -> None: ...


class RealClock:
    """Wall clock (seconds since the Unix epoch) with an optional fixed skew in seconds."""

    def __init__(self, offset_s: float = 0.0) -> None:
        self.offset_s = float(offset_s)

    def now(self) -> float:
        return time.time() + self.offset_s

    def sleep(self, dt: float) -> None:
        if dt > 0:
            time.sleep(dt)


class VirtualClock:
    """Deterministic clock. ``sleep`` and ``advance`` move time; nothing blocks."""

    def __init__(self, t0: float = 1_000_000.0) -> None:
        self.t = float(t0)
        self._lock = threading.Lock()

    def now(self) -> float:
        with self._lock:
            return self.t

    def advance(self, dt: float) -> float:
        with self._lock:
            self.t += max(0.0, float(dt))
            return self.t

    def set(self, t: float) -> None:
        with self._lock:
            self.t = max(self.t, float(t))

    def sleep(self, dt: float) -> None:
        self.advance(dt)


class SkewedClock:
    """Another clock seen through a constant offset (a process whose RTC is wrong by ``offset_s``)."""

    def __init__(self, base: Clock, offset_s: float) -> None:
        self.base, self.offset_s = base, float(offset_s)

    def now(self) -> float:
        return self.base.now() + self.offset_s

    def sleep(self, dt: float) -> None:
        self.base.sleep(dt)


def wait_event(clock: Clock, event: threading.Event, timeout: float) -> bool:
    """Wait up to ``timeout`` seconds or until ``event`` is set. Returns True if the event was set.

    With a real clock this blocks on the event (interruptible). With a virtual clock time simply advances.
    """
    if timeout <= 0:
        return event.is_set()
    if isinstance(clock, (RealClock, SkewedClock)) and not isinstance(getattr(clock, "base", None), VirtualClock):
        return event.wait(timeout)
    if event.is_set():
        return True
    clock.sleep(timeout)
    return event.is_set()
