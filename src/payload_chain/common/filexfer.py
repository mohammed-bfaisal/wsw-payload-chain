# NASA-INSPIRATION:
#   source:   NASA-AMMOS/AIT-DSN@26cde51  ait/dsn/cfdp/machines/sender1.py::Sender1, receiver1.py::Receiver1
#   licence:  MIT
#   role:     DESIGN-REFERENCE
#   what we took:   Metadata / FileData (segment offset) / EOF (file size + checksum) PDU sequence; the receiver
#                   writes each segment at its offset and checks the whole-file checksum before accepting.
#   what we changed and why: own compact PDUs over our framing (not CCSDS 727 PDUs), CRC-32 file checksum, and
#                   a class-2-style NAK round that AIT-DSN's class 1 sender does not have.
#   verified by:    tests/unit/test_filexfer.py, tests/integration/test_faults.py
# NASA-INSPIRATION:
#   source:   nasa/CF@a9c36d6  fsw/src/cf_chunk.c::CF_ChunkListAdd, cf_cfdp_r.c::CF_CFDP_R2_GapCompute,
#             CF_CFDP_R_SendNak, CF_CFDP_R_CheckCrc
#   licence:  Apache-2.0
#   role:     PORTED-IDEA
#   what we took:   received ranges kept as a merged, sorted chunk list; gaps computed against the file size
#                   and sent in a NAK (bounded segment count); file CRC checked once complete.
#   what we changed and why: Python list of [start, end) instead of the fixed-size C array; NAK also asks for
#                   missing metadata/EOF; this is "CFDP-inspired chunked transfer", NOT CFDP-compliant.
#   verified by:    tests/unit/test_filexfer.py::test_chunklist_merge, test_nak_round_recovers_loss
# Pattern AVOIDED (cited only): nasa-itc/cfdp@aa5058f - a bare chunk loop with no offsets and no checksum.
"""CFDP-inspired chunked file transfer (sender + receiver), transport-free.

PDUs (bodies of our frames)::

    FILE_META    JSON {tid, name, size, crc32, sha256, chunk_size, n_chunks, info}
    FILE_DATA    binary  >I tid, >I seq, >I offset, then the bytes
    FILE_EOF     JSON {tid, size, crc32}
    FILE_NAK     JSON {tid, gaps: [[start, end), ...], need_meta, need_eof, round}
    FILE_FIN     JSON {tid, status: OK | CRC_FAIL | TIMEOUT, sha256}
    FILE_FIN_ACK JSON {tid}

The sender is pull-driven (``next_frame(now)``) so a pacing mux decides when bytes go on the wire. A resumed
sender (after a payload restart) sends META + EOF only and lets the receiver's NAK say which ranges it lacks.
"""

from __future__ import annotations

import hashlib
import struct
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .crc import crc32
from .framing import Frame, MsgType

_DATA = struct.Struct(">III")
DATA_HDR = _DATA.size
MAX_NAK_SEGMENTS = 64


def data_frame(tid: int, seq: int, offset: int, data: bytes) -> Frame:
    return Frame(MsgType.FILE_DATA, _DATA.pack(tid, seq, offset) + data)


def parse_data(f: Frame) -> tuple[int, int, int, bytes]:
    tid, seq, off = _DATA.unpack_from(f.body, 0)
    return tid, seq, off, f.body[_DATA.size:]


def tid_of(f: Frame) -> int:
    if f.type == MsgType.FILE_DATA:
        return int(_DATA.unpack_from(f.body, 0)[0])
    return int(f.json()["tid"])


class ChunkList:
    """Merged, sorted list of received [start, end) byte ranges (cf_chunk.c idea)."""

    def __init__(self) -> None:
        self.ranges: list[list[int]] = []

    def add(self, start: int, end: int) -> bool:
        """Insert a range; returns True if it added any new byte."""
        if end <= start:
            return False
        before = self.covered()
        keep: list[list[int]] = []
        for s, e in self.ranges:
            if e < start or s > end:
                keep.append([s, e])
            else:                                 # overlapping or touching: merge
                start, end = min(s, start), max(e, end)
        keep.append([start, end])
        keep.sort()
        self.ranges = keep
        return self.covered() > before

    def covered(self) -> int:
        return sum(e - s for s, e in self.ranges)

    def gaps(self, total: int) -> list[list[int]]:
        out: list[list[int]] = []
        cur = 0
        for s, e in self.ranges:
            if s > cur:
                out.append([cur, min(s, total)])
            cur = max(cur, e)
        if cur < total:
            out.append([cur, total])
        return [g for g in out if g[1] > g[0]]

    def complete(self, total: int) -> bool:
        return not self.gaps(total)


@dataclass
class FileInfo:
    tid: int
    name: str
    data: bytes
    chunk_size: int
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def size(self) -> int:
        return len(self.data)

    def meta(self) -> dict[str, Any]:
        return {"tid": self.tid, "name": self.name, "size": self.size, "crc32": crc32(self.data),
                "sha256": hashlib.sha256(self.data).hexdigest(), "chunk_size": self.chunk_size,
                "n_chunks": (self.size + self.chunk_size - 1) // self.chunk_size, "info": self.info}


class Sender:
    """One outgoing file. States: SENDING -> WAIT_FIN -> DONE | FAILED."""

    def __init__(self, fi: FileInfo, now: float, eof_timeout_s: float = 1.0, max_rounds: int = 25,
                 transfer_timeout_s: float = 120.0, resume: bool = False) -> None:
        self.fi = fi
        self.meta = fi.meta()
        self.eof_timeout_s, self.max_rounds, self.transfer_timeout_s = eof_timeout_s, max_rounds, transfer_timeout_s
        self.t_start = now
        self.state = "SENDING"
        self.reason = ""
        self.rounds = 0
        self.eof_resends = 0
        self.t_eof: float | None = None
        self.bytes_sent = 0
        self.frames_sent = 0
        self.retransmitted = 0
        self.queue: deque[tuple[str, int]] = deque([("meta", 0)])
        if not resume:
            self.queue.extend(("data", off) for off in range(0, fi.size, fi.chunk_size))
        self.queue.append(("eof", 0))

    @property
    def done(self) -> bool:
        return self.state in ("DONE", "FAILED")

    def _make(self, kind: str, off: int) -> Frame:
        if kind == "meta":
            return Frame.of(MsgType.FILE_META, self.meta)
        if kind == "eof":
            return Frame.of(MsgType.FILE_EOF, {"tid": self.fi.tid, "size": self.fi.size, "crc32": self.meta["crc32"]})
        if kind == "finack":
            return Frame.of(MsgType.FILE_FIN_ACK, {"tid": self.fi.tid})
        end = min(off + self.fi.chunk_size, self.fi.size)
        return data_frame(self.fi.tid, off // self.fi.chunk_size, off, self.fi.data[off:end])

    def has_frame(self) -> bool:
        return bool(self.queue)

    def peek_size(self) -> int:
        """Approximate wire size of the next frame (for the token bucket)."""
        if not self.queue:
            return 0
        kind, _ = self.queue[0]
        return self.fi.chunk_size + 40 if kind == "data" else 200

    def next_frame(self, now: float) -> Frame | None:
        if not self.queue:
            return None
        kind, off = self.queue.popleft()
        f = self._make(kind, off)
        self.frames_sent += 1
        if kind == "data":
            self.bytes_sent += len(f.body) - _DATA.size
        if kind == "eof":
            self.t_eof = now
            if self.state == "SENDING":
                self.state = "WAIT_FIN"
        return f

    def handle(self, f: Frame, now: float) -> None:
        if self.done and f.type != MsgType.FILE_FIN:
            return
        d = f.json()
        if f.type == MsgType.FILE_NAK:
            self.rounds += 1
            if self.rounds > self.max_rounds:
                self._fail(f"no completion after {self.max_rounds} NAK rounds")
                return
            pending = set(self.queue)
            if d.get("need_meta") and ("meta", 0) not in pending:
                self.queue.append(("meta", 0))
            cs = self.fi.chunk_size
            for s, e in d.get("gaps", [])[:MAX_NAK_SEGMENTS]:
                s, e = max(0, int(s)), min(self.fi.size, int(e))
                for off in range((s // cs) * cs, e, cs):
                    if ("data", off) not in pending:
                        self.queue.append(("data", off))
                        pending.add(("data", off))
                        self.retransmitted += 1
            if ("eof", 0) not in pending:
                self.queue.append(("eof", 0))
        elif f.type == MsgType.FILE_FIN:
            if not self.done:
                if d.get("status") == "OK":
                    self.state = "DONE"
                else:
                    self._fail(f"receiver reported {d.get('status')}")
            self.queue.clear()
            self.queue.append(("finack", 0))

    def poll(self, now: float) -> None:
        if self.done:
            return
        if now - self.t_start > self.transfer_timeout_s:
            self._fail(f"transfer timeout {self.transfer_timeout_s:.0f} s")
            return
        if self.state == "WAIT_FIN" and not self.queue and self.t_eof is not None \
                and now - self.t_eof > self.eof_timeout_s:
            self.eof_resends += 1
            if self.eof_resends > self.max_rounds:
                self._fail("no answer to EOF")
                return
            self.queue.append(("eof", 0))

    def _fail(self, reason: str) -> None:
        self.state, self.reason = "FAILED", reason
        self.queue.clear()


class Receiver:
    """One incoming file. States: RECEIVING -> COMPLETE | FAILED."""

    def __init__(self, tid: int, now: float, nak_timeout_s: float = 0.6, max_rounds: int = 25,
                 transfer_timeout_s: float = 120.0) -> None:
        self.tid = tid
        self.nak_timeout_s, self.max_rounds, self.transfer_timeout_s = nak_timeout_s, max_rounds, transfer_timeout_s
        self.meta: dict[str, Any] | None = None
        self.eof: dict[str, Any] | None = None
        self.chunks = ChunkList()
        self.segments: dict[int, bytes] = {}
        self.t_start = self.t_progress = now
        self.t_nak = now
        self.rounds = 0
        self.state = "RECEIVING"
        self.reason = ""
        self.data: bytes | None = None
        self.sha256 = ""
        self.duplicates = 0
        self.frames = 0
        self.t_complete: float | None = None

    @property
    def done(self) -> bool:
        return self.state in ("COMPLETE", "FAILED")

    def _size(self) -> int | None:
        if self.meta is not None:
            return int(self.meta["size"])
        if self.eof is not None:
            return int(self.eof["size"])
        return None

    def progress(self) -> float:
        size = self._size()
        return 0.0 if not size else min(1.0, self.chunks.covered() / size)

    def handle(self, f: Frame, now: float) -> list[Frame]:
        self.frames += 1
        if self.done:
            return [self._fin()] if f.type in (MsgType.FILE_EOF, MsgType.FILE_DATA, MsgType.FILE_META) else []
        if f.type == MsgType.FILE_META:
            if self.meta is None:
                self.meta = f.json()
                self.t_progress = now
        elif f.type == MsgType.FILE_DATA:
            _, _, off, data = parse_data(f)
            if self.chunks.add(off, off + len(data)):
                self.segments[off] = data
                self.t_progress = now
            else:
                self.duplicates += 1
        elif f.type == MsgType.FILE_EOF:
            first = self.eof is None
            self.eof = f.json()
            if first:
                self.t_progress = now
            size = self._size()
            if size is not None and self.meta is not None and self.chunks.complete(size):
                return self._finish(now)
            return [self._nak(now)]          # EOF with gaps: NAK at once (class-2 style)
        size = self._size()
        if size is not None and self.meta is not None and self.eof is not None and self.chunks.complete(size):
            return self._finish(now)
        return []

    def _nak(self, now: float) -> Frame:
        self.rounds += 1
        self.t_nak = now
        size = self._size()
        hi = max((e for _, e in self.chunks.ranges), default=0)
        gaps = self.chunks.gaps(size if size is not None else hi)[:MAX_NAK_SEGMENTS]
        return Frame.of(MsgType.FILE_NAK, {"tid": self.tid, "gaps": gaps, "need_meta": self.meta is None,
                                           "need_eof": self.eof is None, "round": self.rounds})

    def poll(self, now: float) -> list[Frame]:
        if self.done:
            return []
        if now - self.t_start > self.transfer_timeout_s or self.rounds >= self.max_rounds:
            self.reason = (f"transfer timeout {self.transfer_timeout_s:.0f} s" if self.rounds < self.max_rounds
                           else f"{self.rounds} NAK rounds without completion")
            self.state = "FAILED"
            return [self._fin("TIMEOUT")]
        if now - self.t_progress > self.nak_timeout_s and now - self.t_nak > self.nak_timeout_s:
            return [self._nak(now)]
        return []

    def _finish(self, now: float) -> list[Frame]:
        assert self.meta is not None
        size = int(self.meta["size"])
        buf = bytearray(size)
        for off, seg in self.segments.items():
            buf[off:off + len(seg)] = seg[: max(0, size - off)]
        data = bytes(buf)
        want = int(self.meta["crc32"])
        if crc32(data) != want or (self.eof is not None and int(self.eof["crc32"]) != want):
            self.state, self.reason = "FAILED", "whole-file CRC-32 mismatch"
            return [self._fin("CRC_FAIL")]
        self.data = data
        self.sha256 = hashlib.sha256(data).hexdigest()
        self.state = "COMPLETE"
        self.t_complete = now
        return [self._fin()]

    def _fin(self, status: str | None = None) -> Frame:
        st = status or ("OK" if self.state == "COMPLETE" else "TIMEOUT")
        return Frame.of(MsgType.FILE_FIN, {"tid": self.tid, "status": st, "sha256": self.sha256})
