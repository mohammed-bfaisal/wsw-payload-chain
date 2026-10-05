"""Channel negotiation state machine: grant, deny, release, idempotent release, watchdog revoke."""

from __future__ import annotations

from payload_chain.obc.arbiter import PAYLOAD_GRANTED, TMTC_ACTIVE, ChannelArbiter


def test_grant_release_cycle():
    a = ChannelArbiter(grant_max_s=60, grant_idle_s=5)
    r = a.request("payload", 0.0)
    assert r["granted"] and a.state == PAYLOAD_GRANTED and a.holder == "payload"
    assert a.request("payload", 0.5)["repeat"]                  # lost GRANT -> same grant again
    assert a.request("other", 0.6) == {"granted": False, "reason": "busy"}
    assert a.release("payload", r["grant_id"], 1.0)["released"]
    assert a.state == TMTC_ACTIVE
    assert not a.release("payload", r["grant_id"], 1.1)["released"]   # duplicate release: acked, no change
    assert a.counters == {"grants": 1, "denies": 1, "releases": 1, "revokes": 0}


def test_inhibit_denies():
    a = ChannelArbiter()
    a.inhibited = True
    assert a.request("payload", 0.0) == {"granted": False, "reason": "inhibited"}


def test_watchdog_revokes_silent_holder():
    a = ChannelArbiter(grant_max_s=60, grant_idle_s=5)
    a.request("payload", 0.0)
    a.seen("payload", 4.0)
    assert a.tick(8.0) is None
    rev = a.tick(9.5)
    assert rev is not None and "silent" in rev["reason"] and a.state == TMTC_ACTIVE


def test_watchdog_revokes_overlong_grant():
    a = ChannelArbiter(grant_max_s=10, grant_idle_s=5)
    a.request("payload", 0.0)
    for t in range(1, 11):
        a.seen("payload", float(t))
        assert a.tick(float(t)) is None
    rev = a.tick(10.5)
    assert rev is not None and "held" in rev["reason"]


def test_stale_release_after_revoke_does_not_release_new_grant():
    a = ChannelArbiter(grant_max_s=60, grant_idle_s=1)
    g1 = a.request("payload", 0.0)["grant_id"]
    assert a.tick(2.0) is not None
    g2 = a.request("payload", 3.0)["grant_id"]
    assert not a.release("payload", g1, 3.1)["released"] and a.state == PAYLOAD_GRANTED
    assert a.release("payload", g2, 3.2)["released"]
