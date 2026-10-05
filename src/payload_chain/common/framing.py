"""Length-prefixed frames with a header and a CRC-32.

Wire layout (big-endian)::

    SYNC   2  b"WP"
    LEN    4  number of bytes that follow LEN (header + body + CRC)
    VER    1  protocol version (1)
    TYPE   1  MsgType
    SEQ    4  per-sender sequence number
    TS     8  sender clock, seconds (float64)
    BODY   n
    CRC    4  CRC-32 over VER..BODY

The sync word lets a stream decoder resynchronise after a corrupted length field. Frames on UDP carry one
frame per datagram. Control bodies are UTF-8 JSON; FILE_DATA bodies are a small binary header + raw bytes
(see ``filexfer``).
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

from .crc import crc32

SYNC = b"WP"
VERSION = 1
_LEN = struct.Struct(">I")
_HDR = struct.Struct(">BBId")
MIN_LEN = _HDR.size + 4
MAX_FRAME = 1 << 22          # 4 MiB: anything larger is a corrupted length


class MsgType(IntEnum):
    HEARTBEAT = 1
    TC = 2                 # ground -> OBC command (JSON)
    TC_ACK = 3             # OBC -> ground acceptance / completion report
    TM_HK = 4              # OBC -> ground housekeeping + ADCS telemetry
    EVENT = 5              # any -> ground event message
    CAPTURE_CMD = 10       # OBC -> payload: take an image now, with ADCS state at exposure
    CAPTURE_DONE = 11      # payload -> OBC: image stored
    PL_CMD = 12            # OBC -> payload: STOP / PAUSE / RESUME / TIMEOUT (arducam-style)
    CH_REQUEST = 20        # payload -> OBC: may I use the WiFi channel?
    CH_GRANT = 21
    CH_DENY = 22
    CH_RELEASE = 23        # payload -> OBC: channel free again
    CH_REVOKE = 24         # OBC -> payload: watchdog took the channel back
    CH_RELEASE_ACK = 25
    FILE_META = 30
    FILE_DATA = 31
    FILE_EOF = 32
    FILE_NAK = 33
    FILE_FIN = 34
    FILE_FIN_ACK = 35


class FrameError(ValueError):
    """Any frame that must be dropped."""


class CrcError(FrameError):
    pass


class VersionError(FrameError):
    pass


class TruncatedError(FrameError):
    pass


@dataclass
class Frame:
    type: MsgType
    body: bytes = b""
    seq: int = 0
    ts: float = 0.0
    version: int = VERSION
    meta: dict[str, Any] = field(default_factory=dict, compare=False)   # local only (route, arrival time)

    def json(self) -> dict[str, Any]:
        out = json.loads(self.body.decode("utf-8")) if self.body else {}
        if not isinstance(out, dict):
            raise FrameError("JSON body is not an object")
        return out

    @classmethod
    def of(cls, type_: MsgType, obj: dict[str, Any] | None = None, seq: int = 0, ts: float = 0.0) -> Frame:
        body = json.dumps(obj or {}, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return cls(type_, body, seq, ts)


def encode(frame: Frame) -> bytes:
    inner = _HDR.pack(frame.version & 0xFF, int(frame.type), frame.seq & 0xFFFFFFFF, float(frame.ts)) + frame.body
    inner += crc32(inner).to_bytes(4, "big")
    return SYNC + _LEN.pack(len(inner)) + inner


def decode(buf: bytes) -> Frame:
    """Decode exactly one complete frame (a UDP datagram)."""
    if len(buf) < 6 or buf[:2] != SYNC:
        raise TruncatedError("short or missing sync") if len(buf) < 6 else FrameError("bad sync")
    (n,) = _LEN.unpack_from(buf, 2)
    if n < MIN_LEN or n > MAX_FRAME:
        raise FrameError(f"bad length {n}")
    if len(buf) < 6 + n:
        raise TruncatedError(f"need {6 + n} bytes, have {len(buf)}")
    return _decode_inner(bytes(buf[6:6 + n]))


def _decode_inner(inner: bytes) -> Frame:
    if crc32(inner[:-4]) != int.from_bytes(inner[-4:], "big"):
        raise CrcError("CRC-32 mismatch")
    ver, typ, seq, ts = _HDR.unpack_from(inner, 0)
    if ver != VERSION:
        raise VersionError(f"version {ver} (expected {VERSION})")
    try:
        mt = MsgType(typ)
    except ValueError as e:
        raise FrameError(f"unknown type {typ}") from e
    return Frame(mt, inner[_HDR.size:-4], seq, ts, ver)


class StreamDecoder:
    """Incremental decoder for a byte stream (TCP). Bad frames are counted and skipped, never raised."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.errors: dict[str, int] = {}

    def _err(self, kind: str) -> None:
        self.errors[kind] = self.errors.get(kind, 0) + 1

    def feed(self, data: bytes) -> list[Frame]:
        self.buf += data
        out: list[Frame] = []
        while True:
            i = self.buf.find(SYNC)
            if i < 0:
                if self.buf:
                    keep = self.buf[-1:] if self.buf[-1:] == SYNC[:1] else b""
                    if len(self.buf) > len(keep):
                        self._err("garbage")
                    self.buf = bytearray(keep)
                return out
            if i > 0:
                self._err("garbage")
                del self.buf[:i]
            if len(self.buf) < 6:
                return out
            (n,) = _LEN.unpack_from(self.buf, 2)
            if n < MIN_LEN or n > MAX_FRAME:
                self._err("length")
                del self.buf[:1]           # resync on the next sync word
                continue
            if len(self.buf) < 6 + n:
                return out
            inner = bytes(self.buf[6:6 + n])
            try:
                f = _decode_inner(inner)
            except CrcError:
                self._err("crc")
                del self.buf[:1]
                continue
            except VersionError:
                self._err("version")
                del self.buf[:6 + n]
                continue
            except FrameError:
                self._err("type")
                del self.buf[:6 + n]
                continue
            del self.buf[:6 + n]
            out.append(f)
