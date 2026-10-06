"""Client for the twin's payload WiFi link (``payload_link``, JSON lines; docs/LINK_SCHEMA.md).

The twin plays the OBC side of that link: when its onboard software executes TC(8,1) function 2 (capture), it
renders a frame and pushes ``{"type": "capture", "id", "t_exposure", "utc", "source", "adcs": {q, w_dps, mode,
pointing_err_deg}, "target", "image_jpeg_b64", "camera": {...}, "link"}`` to the connected payload computer. The
payload computer may send ``{"type": "status"}`` and gets ``{"type": "status", "link", "sent", "lost",
"handovers"}``. The WiFi model roams between access points; a handover drops the TCP session, so this client
reconnects with backoff (0.25 .. 4 s) like a real WiFi client would.

Channel negotiation (satsim fcbb4e8, E3-02, opt-in): ``send()`` puts any JSON message on the link and the
twin's answers (``channel_grant`` / ``channel_deny`` / ``downlink_ack`` / ``downlink_nack`` /
``channel_release_ack`` / ``channel_status`` / ``channel_revoke`` / ``error``) land in ``replies``
(``wait_reply``); ``satsim_io/channel.py`` builds the request / downlink / release protocol on top.

The first 20 lines received are kept raw (``first_lines``) so a schema change shows up in the logs and tests.
"""

from __future__ import annotations

import base64
import json
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..common import logs
from ..obc.adcs_source import AdcsRecord

log = logs.get("satsim.link")
REQUIRED = {"type", "id", "t_exposure", "adcs"}
KNOWN = REQUIRED | {"utc", "source", "target", "image_jpeg_b64", "camera", "link"}
REPLY_TYPES = {"channel_grant", "channel_deny", "downlink_ack", "downlink_nack", "channel_release_ack",
               "channel_status", "channel_revoke", "error"}


class SchemaError(ValueError):
    pass


@dataclass
class CaptureJob:
    id: int
    t_exposure: float                     # twin time (s) of the exposure
    adcs: AdcsRecord                      # ADCS state at exposure, as the twin's OBC reports it (TWIN)
    jpeg: bytes | None
    camera: dict[str, Any] = field(default_factory=dict)
    utc: str | None = None
    link: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> CaptureJob:
        missing = REQUIRED - set(d)
        if missing or d.get("type") != "capture":
            raise SchemaError(f"not a capture job (missing {sorted(missing)}, type {d.get('type')!r})")
        a = d["adcs"]
        if not isinstance(a, dict) or "q" not in a or "w_dps" not in a:
            raise SchemaError("adcs block needs q and w_dps")
        rec = AdcsRecord(float(d["t_exposure"]), [float(x) for x in a["q"]], [float(x) for x in a["w_dps"]],
                         str(a.get("mode", "?")), "TWIN",
                         {k: v for k, v in a.items() if k not in ("q", "w_dps", "mode")})
        b64 = d.get("image_jpeg_b64")
        return cls(int(d["id"]), float(d["t_exposure"]), rec, base64.b64decode(b64) if b64 else None,
                   dict(d.get("camera") or {}), d.get("utc"), d.get("link"),
                   {k: v for k, v in d.items() if k not in KNOWN})

    def to_json(self) -> dict[str, Any]:
        return {"type": "capture", "id": self.id, "t_exposure": self.t_exposure, "utc": self.utc,
                "source": "twin", "adcs": {"q": self.adcs.q, "w_dps": self.adcs.w_dps, "mode": self.adcs.mode,
                                           **self.adcs.extra},
                "image_jpeg_b64": base64.b64encode(self.jpeg).decode() if self.jpeg else None,
                "camera": self.camera, "link": self.link}


class PayloadLinkClient:
    """Connects as the payload computer; capture jobs land in ``jobs``; reconnects after every drop."""

    def __init__(self, host: str, port: int, name: str = "twin-payload-link") -> None:
        self.host, self.port, self.name = host, port, name
        self.jobs: deque[CaptureJob] = deque()
        self.replies: deque[dict[str, Any]] = deque()
        self.status: dict[str, Any] | None = None
        self.first_lines: list[str] = []
        self.schema_errors: list[str] = []
        self.connects = 0
        self.drops = 0
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._got = threading.Condition()
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, name=name, daemon=True)

    def start(self) -> PayloadLinkClient:
        self._t.start()
        return self

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def wait_connected(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end and not self.connected:
            time.sleep(0.02)
        return self.connected

    def _loop(self) -> None:
        backoff = 0.25
        while not self._stop.is_set():
            try:
                s = socket.create_connection((self.host, self.port), timeout=2.0)
            except OSError:
                self._stop.wait(backoff)
                backoff = min(4.0, backoff * 2)
                continue
            backoff = 0.25
            s.settimeout(0.2)
            with self._lock:
                self._sock = s
            self.connects += 1
            buf = bytearray()
            while not self._stop.is_set():
                try:
                    chunk = s.recv(1 << 20)
                except TimeoutError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, _, rest = bytes(buf).partition(b"\n")
                    buf = bytearray(rest)
                    self._line(line)
            with self._lock:
                self._sock = None
            try:
                s.close()
            except OSError:
                pass
            if not self._stop.is_set():
                self.drops += 1
                log.info("payload link dropped (WiFi handover?); reconnecting")

    def _line(self, line: bytes) -> None:
        text = line.decode("utf-8", "replace")
        try:
            d = json.loads(text)
        except json.JSONDecodeError as e:
            self.schema_errors.append(f"not JSON: {e}")
            if len(self.first_lines) < 20:
                self.first_lines.append(text[:300])
            return
        if len(self.first_lines) < 20:          # parseable record of the schema, JPEG elided
            b64 = d.get("image_jpeg_b64") if isinstance(d, dict) else None
            shown = {**d, "image_jpeg_b64": f"<{len(b64)} base64 chars>"} if b64 else d
            self.first_lines.append(json.dumps(shown))
            log.info("payload link line %d: %s", len(self.first_lines), self.first_lines[-1][:300])
        with self._got:
            if d.get("type") == "status":
                self.status = d
            elif d.get("type") in REPLY_TYPES:
                self.replies.append(d)
            else:
                try:
                    self.jobs.append(CaptureJob.from_json(d))
                except SchemaError as e:
                    self.schema_errors.append(str(e))
                    log.warning("payload link: %s", e)
            self._got.notify_all()

    def send(self, msg: dict[str, Any]) -> bool:
        """One JSON line to the twin; False when not connected (the caller retries after reconnect)."""
        with self._lock:
            s = self._sock
        if s is None:
            return False
        try:
            s.sendall((json.dumps(msg) + "\n").encode())
            return True
        except OSError:
            return False

    def request_status(self) -> bool:
        return self.send({"type": "status"})

    def wait_reply(self, types: set[str] | frozenset[str], timeout: float) -> dict[str, Any] | None:
        """First reply of one of ``types`` (replies of other types stay queued); None on timeout."""
        end = time.monotonic() + timeout
        with self._got:
            while True:
                for d in list(self.replies):
                    if d.get("type") in types:
                        self.replies.remove(d)
                        return d
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._got.wait(left)

    def wait_job(self, timeout: float, after_id: int | None = None) -> CaptureJob | None:
        end = time.monotonic() + timeout
        with self._got:
            while True:
                while self.jobs:
                    j = self.jobs.popleft()
                    if after_id is None or j.id > after_id:
                        return j
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._got.wait(left)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            s = self._sock
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
        self._t.join(2.0)
