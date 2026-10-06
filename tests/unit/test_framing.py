"""Framing + CRC-32: round trip, corrupted, truncated, wrong version, stream resync."""

from __future__ import annotations

import random
import struct

import pytest

from payload_chain.common import framing as F
from payload_chain.common.crc import CHECK_VALUE, crc32, crc32_reference


def test_crc32_check_value_and_reference_agree():
    assert crc32(b"123456789") == CHECK_VALUE
    rng = random.Random(1)
    for n in (0, 1, 7, 64, 1000):
        data = bytes(rng.randrange(256) for _ in range(n))
        assert crc32(data) == crc32_reference(data)


def test_round_trip_json_and_binary():
    f = F.Frame.of(F.MsgType.TC, {"cmd": "CAPTURE_AT", "rel_s": 15}, seq=7, ts=123.25)
    g = F.decode(F.encode(f))
    assert (g.type, g.seq, g.ts, g.json()) == (F.MsgType.TC, 7, 123.25, {"cmd": "CAPTURE_AT", "rel_s": 15})
    b = F.Frame(F.MsgType.FILE_DATA, bytes(range(256)) * 4, seq=2**32 - 1)
    assert F.decode(F.encode(b)).body == b.body


def test_corrupted_frame_rejected():
    raw = bytearray(F.encode(F.Frame.of(F.MsgType.TM_HK, {"x": 1})))
    raw[12] ^= 0x01
    with pytest.raises(F.CrcError):
        F.decode(bytes(raw))


def test_truncated_frame_rejected():
    raw = F.encode(F.Frame.of(F.MsgType.TM_HK, {"x": 1}))
    for cut in (3, 10, len(raw) - 1):
        with pytest.raises(F.TruncatedError):
            F.decode(raw[:cut])


def test_wrong_version_rejected():
    f = F.Frame.of(F.MsgType.TM_HK, {"x": 1})
    f.version = 2
    with pytest.raises(F.VersionError):
        F.decode(F.encode(f))


def test_unknown_type_and_bad_length_rejected():
    raw = bytearray(F.encode(F.Frame.of(F.MsgType.TM_HK)))
    raw[7] = 250                                           # TYPE byte
    inner = bytes(raw[6:-4])
    raw[-4:] = crc32(inner).to_bytes(4, "big")
    with pytest.raises(F.FrameError):
        F.decode(bytes(raw))
    with pytest.raises(F.FrameError):
        F.decode(F.SYNC + struct.pack(">I", 3) + b"\x00" * 10)


def test_stream_decoder_split_and_resync():
    frames = [F.Frame.of(F.MsgType.TM_HK, {"i": i}, seq=i) for i in range(20)]
    stream = bytearray()
    for i, f in enumerate(frames):
        raw = bytearray(F.encode(f))
        if i == 5:
            raw[15] ^= 0xFF                                # corrupted body -> CRC error
        if i == 9:
            stream += b"noise\x00WP"                       # garbage with a false sync
        if i == 12:
            v = F.Frame.of(F.MsgType.TM_HK, {"i": "v2"})
            v.version = 9
            stream += F.encode(v)
        stream += raw
    dec = F.StreamDecoder()
    got: list[F.Frame] = []
    rng = random.Random(3)
    pos = 0
    while pos < len(stream):
        n = rng.randint(1, 37)
        got += dec.feed(bytes(stream[pos:pos + n]))
        pos += n
    seqs = [g.seq for g in got]
    assert seqs == [i for i in range(20) if i != 5]
    assert dec.errors.get("crc", 0) >= 1 and dec.errors.get("version", 0) == 1


def test_stream_decoder_truncated_tail_waits():
    raw = F.encode(F.Frame.of(F.MsgType.TC, {"a": 1}))
    dec = F.StreamDecoder()
    assert dec.feed(raw[:-3]) == []
    assert [f.json() for f in dec.feed(raw[-3:])] == [{"a": 1}]
