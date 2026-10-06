"""CFDP-inspired chunked transfer: chunk list, gaps, NAK round, duplicates, reorder, resume, failure."""

from __future__ import annotations

import hashlib
import random

from payload_chain.common.filexfer import ChunkList, FileInfo, Receiver, Sender
from payload_chain.common.framing import MsgType, decode, encode


def _data(n: int = 50_000, seed: int = 4) -> bytes:
    return random.Random(seed).randbytes(n)


def test_chunklist_merge():
    c = ChunkList()
    assert c.add(10, 20) and c.add(30, 40) and c.add(20, 30)
    assert c.ranges == [[10, 40]]
    assert not c.add(15, 25)                       # duplicate adds nothing
    assert c.gaps(50) == [[0, 10], [40, 50]]
    c.add(0, 10)
    c.add(40, 50)
    assert c.complete(50)


def _run(sender: Sender, rx: Receiver, keep, now: float = 0.0, max_steps: int = 100_000, dt: float = 0.01):
    """Drive sender <-> receiver; ``keep(frame)`` returns the list of frames delivered (loss/dup)."""
    t = now
    for _ in range(max_steps):
        f = sender.next_frame(t)
        if f is not None:
            for g in keep(decode(encode(f))):
                for back in rx.handle(g, t):
                    sender.handle(back, t)
        for back in rx.poll(t):
            sender.handle(back, t)
        sender.poll(t)
        if sender.done and rx.done:
            return t
        t += dt
    raise AssertionError("did not finish")


def test_clean_transfer_bit_identical():
    d = _data()
    s = Sender(FileInfo(1, "a.jpg", d, 1024), 0.0)
    r = Receiver(1, 0.0)
    _run(s, r, lambda f: [f])
    assert s.state == "DONE" and r.state == "COMPLETE"
    assert r.data == d and r.sha256 == hashlib.sha256(d).hexdigest() and s.retransmitted == 0


def test_nak_round_recovers_loss():
    d = _data()
    rng = random.Random(9)
    s = Sender(FileInfo(2, "a.jpg", d, 1000), 0.0)
    r = Receiver(2, 0.0, nak_timeout_s=0.2)
    _run(s, r, lambda f: [] if rng.random() < 0.3 else [f])
    assert r.state == "COMPLETE" and r.data == d and s.retransmitted > 0 and r.rounds >= 1


def test_duplicates_and_reordering():
    d = _data(20_000)
    rng = random.Random(5)
    held: list = []

    def chaos(f):
        out = [f, f] if rng.random() < 0.3 else [f]
        if rng.random() < 0.3:
            held.append(f)
            return []
        if held and rng.random() < 0.5:
            out.append(held.pop(0))
        return out

    s = Sender(FileInfo(3, "a.jpg", d, 512), 0.0)
    r = Receiver(3, 0.0, nak_timeout_s=0.1)
    _run(s, r, chaos)
    assert r.data == d and r.duplicates > 0


def test_resume_sends_only_gaps():
    d = _data(30_000)
    r = Receiver(4, 0.0)
    first = Sender(FileInfo(4, "a.jpg", d, 1000), 0.0)
    for _ in range(18):                            # META + 17 chunks, then the sender "crashes"
        f = first.next_frame(0.0)
        assert f is not None
        r.handle(f, 0.0)
    resumed = Sender(FileInfo(4, "a.jpg", d, 1000), 1.0, resume=True)
    _run(resumed, r, lambda f: [f], now=1.0)
    assert r.data == d
    assert resumed.retransmitted == 13             # only the 13 missing chunks travel again


def test_meta_lost_is_requested():
    d = _data(5000)
    s = Sender(FileInfo(5, "a.jpg", d, 1000), 0.0)
    r = Receiver(5, 0.0, nak_timeout_s=0.1)
    dropped = {"meta": False}

    def drop_first_meta(f):
        if f.type == MsgType.FILE_META and not dropped["meta"]:
            dropped["meta"] = True
            return []
        return [f]

    _run(s, r, drop_first_meta)
    assert r.state == "COMPLETE" and r.data == d


def test_total_loss_is_reported_cleanly():
    d = _data(5000)
    s = Sender(FileInfo(6, "a.jpg", d, 1000), 0.0, eof_timeout_s=0.2, max_rounds=3, transfer_timeout_s=5)
    r = Receiver(6, 0.0, nak_timeout_s=0.2, max_rounds=3, transfer_timeout_s=5)
    t = 0.0
    while not s.done and t < 30:
        s.next_frame(t)              # everything is lost
        r.poll(t)
        s.poll(t)
        t += 0.05
    assert s.state == "FAILED" and s.reason
    assert r.state == "FAILED" and r.reason


def test_crc_mismatch_reported():
    d = _data(3000)
    s = Sender(FileInfo(7, "a.jpg", d, 1000), 0.0)
    s.meta["crc32"] ^= 1                           # sender metadata disagrees with the data
    r = Receiver(7, 0.0)
    _run(s, r, lambda f: [f])
    assert r.state == "FAILED" and "CRC" in r.reason and s.state == "FAILED"
