"""Channel negotiation and payload downlink on the twin's ``payload_link`` (satsim fcbb4e8, E3-02, opt-in).

MODEL, not measured: the twin's arbiter (TMTC_ACTIVE <-> PAYLOAD_GRANTED) and its 802.11g air-time model
(RSSI rate steps x MAC efficiency 0.5). Nothing changes in the twin until we send a ``channel_*`` message.

The twin's WiFi model roams between access points and a handover drops the TCP session. ``TwinChannel`` then
waits for ``PayloadLinkClient`` to reconnect, re-requests the channel (a repeated request by the holder repeats
the grant) and re-sends the chunk that was not acknowledged. A ``downlink_nack`` ("no link" while roaming, or
"no grant" after a revoke) is handled the same way. Message names follow docs/CHANNEL_NEGOTIATION.md.
"""

from __future__ import annotations

import time
from typing import Any

from ..common import logs
from .link import PayloadLinkClient

log = logs.get("satsim.channel")
LABEL = "MODEL (satsim fcbb4e8 air-time model, not measured)"


class ChannelError(RuntimeError):
    pass


class TwinChannel:
    def __init__(self, client: PayloadLinkClient, holder: str = "pl1", mode: str = "dual",
                 reply_timeout_s: float = 3.0, reconnect_timeout_s: float = 15.0, max_retries: int = 20) -> None:
        self.client, self.holder, self.mode = client, holder, mode
        self.reply_timeout_s, self.reconnect_timeout_s, self.max_retries = (reply_timeout_s, reconnect_timeout_s,
                                                                            max_retries)
        self.grant: dict[str, Any] | None = None
        self.acks: list[dict[str, Any]] = []
        self.rerequests = 0
        self.resends = 0

    @property
    def grant_id(self) -> int | None:
        return None if self.grant is None else int(self.grant["grant_id"])

    def _ask(self, msg: dict[str, Any], types: set[str]) -> dict[str, Any] | None:
        if not self.client.wait_connected(self.reconnect_timeout_s):
            return None
        if not self.client.send(msg):
            return None
        return self.client.wait_reply(types | {"error"}, self.reply_timeout_s)

    def request(self, size: int = 0) -> dict[str, Any]:
        for _ in range(self.max_retries):
            r = self._ask({"type": "channel_request", "holder": self.holder, "mode": self.mode, "size": int(size)},
                          {"channel_grant", "channel_deny"})
            if r is None:
                continue                                    # session dropped (roam): reconnect and ask again
            if r.get("type") != "channel_grant":
                raise ChannelError(f"channel refused: {r}")
            self.grant = r
            return r
        raise ChannelError("no channel_grant after retries (link down?)")

    def downlink(self, data: bytes, chunk: int = 500_000) -> list[dict[str, Any]]:
        """Send ``data`` in chunks of ``chunk`` bytes (the twin counts bytes; it does not store them)."""
        if self.grant is None:
            self.request(len(data))
        off = 0
        tries = 0
        while off < len(data):
            n = min(chunk, len(data) - off)
            r = self._ask({"type": "downlink", "grant_id": self.grant_id, "bytes": n},
                          {"downlink_ack", "downlink_nack"})
            if r is not None and r.get("type") == "downlink_ack":
                self.acks.append(r)
                off += n
                tries = 0
                continue
            tries += 1
            self.resends += 1
            if tries > self.max_retries:
                raise ChannelError(f"chunk at offset {off} not acknowledged: {r}")
            log.info("downlink chunk at %d not acked (%s); re-requesting the channel", off, r)
            if r is not None and r.get("type") == "downlink_nack" and "no link" in str(r.get("reason")):
                time.sleep(0.2)                              # roaming: let the link come back
            self.rerequests += 1
            self.request(len(data) - off)
        return self.acks

    def release(self) -> dict[str, Any] | None:
        if self.grant is None:
            return None
        r = None
        for _ in range(self.max_retries):
            r = self._ask({"type": "channel_release", "grant_id": self.grant_id}, {"channel_release_ack"})
            if r is not None:
                break
        self.grant = None
        return r

    def status(self) -> dict[str, Any] | None:
        return self._ask({"type": "channel_status"}, {"channel_status"})
