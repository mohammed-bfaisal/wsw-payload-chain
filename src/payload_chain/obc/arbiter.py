"""Channel arbiter (challenge steps 4 and 6): who may use the WiFi channel to the ground.

States and transitions (docs/CHANNEL_NEGOTIATION.md has the diagram)::

    TMTC_ACTIVE --CH_REQUEST(holder)--> PAYLOAD_GRANTED       reply CH_GRANT {grant_id, max_s}
    TMTC_ACTIVE --CH_REQUEST, refused-> TMTC_ACTIVE           reply CH_DENY {reason} (inhibited)
    PAYLOAD_GRANTED --CH_REQUEST(same holder)--> same          reply CH_GRANT again (lost-grant retry)
    PAYLOAD_GRANTED --CH_REQUEST(other)--> same                reply CH_DENY busy
    PAYLOAD_GRANTED --CH_RELEASE(holder)--> TMTC_ACTIVE       reply CH_RELEASE_ACK
    PAYLOAD_GRANTED --watchdog: held > grant_max_s or holder silent > grant_idle_s--> TMTC_ACTIVE
                                                               send CH_REVOKE {reason}

A CH_RELEASE for a grant that is no longer current is acknowledged (idempotent) and changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TMTC_ACTIVE = "TMTC_ACTIVE"
PAYLOAD_GRANTED = "PAYLOAD_GRANTED"


@dataclass
class ChannelArbiter:
    grant_max_s: float = 60.0
    grant_idle_s: float = 5.0
    state: str = TMTC_ACTIVE
    holder: str | None = None
    grant_id: int = 0
    t_granted: float = 0.0
    t_seen: float = 0.0
    inhibited: bool = False                # operator can refuse grants (e.g. during a critical TC session)
    history: list[dict[str, Any]] = field(default_factory=list)
    counters: dict[str, int] = field(default_factory=lambda: {"grants": 0, "denies": 0, "releases": 0,
                                                              "revokes": 0})

    def _log(self, now: float, event: str, **kw: Any) -> None:
        self.history.append({"t": now, "event": event, "state": self.state, **kw})
        del self.history[:-200]

    def request(self, holder: str, now: float) -> dict[str, Any]:
        if self.state == PAYLOAD_GRANTED:
            if holder == self.holder:
                self.t_seen = now
                return {"granted": True, "grant_id": self.grant_id, "max_s": self.grant_max_s, "repeat": True}
            self.counters["denies"] += 1
            self._log(now, "deny", holder=holder, reason="busy")
            return {"granted": False, "reason": "busy"}
        if self.inhibited:
            self.counters["denies"] += 1
            self._log(now, "deny", holder=holder, reason="inhibited")
            return {"granted": False, "reason": "inhibited"}
        self.grant_id += 1
        self.state, self.holder, self.t_granted, self.t_seen = PAYLOAD_GRANTED, holder, now, now
        self.counters["grants"] += 1
        self._log(now, "grant", holder=holder, grant_id=self.grant_id)
        return {"granted": True, "grant_id": self.grant_id, "max_s": self.grant_max_s}

    def release(self, holder: str, grant_id: int | None, now: float) -> dict[str, Any]:
        current = self.state == PAYLOAD_GRANTED and holder == self.holder and grant_id in (None, self.grant_id)
        if current:
            self.state, self.holder = TMTC_ACTIVE, None
            self.counters["releases"] += 1
            self._log(now, "release", holder=holder, grant_id=grant_id, held_s=round(now - self.t_granted, 3))
        return {"released": current, "grant_id": grant_id}

    def seen(self, holder: str, now: float) -> None:
        if self.state == PAYLOAD_GRANTED and holder == self.holder:
            self.t_seen = now

    def tick(self, now: float) -> dict[str, Any] | None:
        """Watchdog. Returns a revoke record (to send as CH_REVOKE) or None."""
        if self.state != PAYLOAD_GRANTED:
            return None
        reason = None
        if now - self.t_granted > self.grant_max_s:
            reason = f"grant held {now - self.t_granted:.1f} s > {self.grant_max_s:.0f} s"
        elif now - self.t_seen > self.grant_idle_s:
            reason = f"holder silent {now - self.t_seen:.1f} s > {self.grant_idle_s:.0f} s"
        if reason is None:
            return None
        rec = {"holder": self.holder, "grant_id": self.grant_id, "reason": reason}
        self.state, self.holder = TMTC_ACTIVE, None
        self.counters["revokes"] += 1
        self._log(now, "revoke", **rec)
        return rec

    def reset(self, now: float) -> None:
        """OBC restart: nothing is granted."""
        self.state, self.holder = TMTC_ACTIVE, None
        self._log(now, "reset")
