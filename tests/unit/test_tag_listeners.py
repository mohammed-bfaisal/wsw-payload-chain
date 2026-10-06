"""ObcCore.tag_listeners (E3-01 follow-up): insert / reschedule / cancel reach the listener; a failing listener
is reported as an event and never stops the OBC's own schedule."""

from __future__ import annotations

from payload_chain.common import config as C
from payload_chain.harness import Chain


def test_tag_listener_sees_insert_reschedule_cancel_and_failure_is_an_event(tmp_path):
    ch = Chain(C.load(), tmp_path)
    seen: list[tuple[str, int, float]] = []
    ch.obc.tag_listeners.append(lambda kind, e, now: seen.append((kind, e.cmd_number, e.time_tag)))
    ch.run(0.1)
    ch.tc("CAPTURE", rel_s=5.0)
    ch.run(0.2)
    n = seen[0][1]
    ch.tc("RESCHEDULE", cmd_number=n, rel_s=8.0)
    ch.run(0.2)
    ch.tc("CANCEL", cmd_number=n)
    ch.run(0.2)
    assert [k for k, *_ in seen] == ["insert", "reschedule", "cancel"]
    assert seen[1][2] > seen[0][2]

    def boom(kind, e, now):
        raise RuntimeError("twin down")

    ch.obc.tag_listeners[:] = [boom]
    ch.tc("CAPTURE", rel_s=1.0)
    assert ch.run_until(lambda: bool(ch.ground.images), 30)
    assert any("time-tag mirror failed" in str(ev.get("msg", ev)) for ev in ch.obc.events)
