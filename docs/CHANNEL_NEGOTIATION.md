# Channel negotiation (challenge steps 4 and 6)

The OBC owns the WiFi channel to the ground (the TMTC channel). Before the payload computer may send its image,
it asks the OBC for the channel; when it is done it gives it back and the OBC resumes normal TMTC. Code:
`src/payload_chain/obc/arbiter.py` (OBC side), `src/payload_chain/payload/uploader.py` (payload side).

## OBC state machine

```mermaid
stateDiagram-v2
    [*] --> TMTC_ACTIVE
    TMTC_ACTIVE --> PAYLOAD_GRANTED: CH_REQUEST / CH_GRANT {grant_id, max_s}
    TMTC_ACTIVE --> TMTC_ACTIVE: CH_REQUEST while inhibited / CH_DENY {inhibited}
    PAYLOAD_GRANTED --> PAYLOAD_GRANTED: CH_REQUEST same holder / CH_GRANT again (lost-grant retry)
    PAYLOAD_GRANTED --> PAYLOAD_GRANTED: CH_REQUEST other holder / CH_DENY {busy}
    PAYLOAD_GRANTED --> TMTC_ACTIVE: CH_RELEASE {grant_id} / CH_RELEASE_ACK, flush TM backlog
    PAYLOAD_GRANTED --> TMTC_ACTIVE: watchdog (held > grant_max_s or holder silent > grant_idle_s) / CH_REVOKE {reason}
    PAYLOAD_GRANTED --> TMTC_ACTIVE: OBC reboot (nothing is granted after boot)
```

Text form (for terminals without Mermaid):

```
                 CH_REQUEST -> CH_GRANT
  TMTC_ACTIVE ---------------------------------> PAYLOAD_GRANTED
      ^   |  CH_REQUEST (inhibited) -> CH_DENY        |   |  CH_REQUEST (same holder) -> CH_GRANT (repeat)
      |   +--<--+                                     |   |  CH_REQUEST (other)       -> CH_DENY busy
      |                                               |   v
      +-------- CH_RELEASE -> CH_RELEASE_ACK ---------+
      +-------- watchdog -> CH_REVOKE ----------------+
      +-------- OBC reboot ---------------------------+
```

## Payload (uploader) state machine

```
  IDLE --image on the card--> REQUESTING --CH_GRANT--> SENDING --FIN OK or FAILED--> RELEASING --CH_RELEASE_ACK--> IDLE
                               ^   |  CH_DENY: retry every request_retry_s   |
                               |   +-------------------------------------- |
                               +---- CH_REVOKE or OBC reboot (HEARTBEAT boot) -- transfer kept, resumes from gaps
```

## Messages (framed; JSON bodies)

| Message | Direction | Body |
|---|---|---|
| CH_REQUEST | payload -> OBC | `{holder, tid, size}` |
| CH_GRANT | OBC -> payload | `{granted: true, grant_id, max_s[, repeat]}` |
| CH_DENY | OBC -> payload | `{granted: false, reason: busy / inhibited}` |
| CH_RELEASE | payload -> OBC | `{holder, grant_id, tid, result}` |
| CH_RELEASE_ACK | OBC -> payload | `{released: bool, grant_id}` (a stale or duplicate release is acked, changes nothing) |
| CH_REVOKE | OBC -> payload | `{holder, grant_id, reason}` |
| HEARTBEAT | payload -> OBC | every 1 s while SENDING (keeps the idle watchdog quiet when image frames go direct) |

## Timeouts (config `chain`)

| Knob | Default | Role |
|---|---|---|
| `request_retry_s` | 1.0 | payload re-sends CH_REQUEST / CH_RELEASE until answered (lost messages) |
| `grant_idle_s` | 5 | watchdog: revoke if the holder is silent this long (payload crashed mid-transfer) |
| `grant_max_s` | 60 | watchdog: longest any grant may be held (a stuck payload can never keep the channel) |

## What happens to telemetry while the payload holds the channel

* `channel_mode: exclusive` (the challenge's steps 4-6 taken literally): the OBC sends nothing to the ground;
  TM, acks and events are kept in a backlog (`hk_backlog` frames) and flushed, with their original timestamps,
  on release or revoke. The ground sees a telemetry gap as long as the transfer.
* `channel_mode: dual` (the bonus): TM keeps flowing during the transfer. On the `via_obc` route all ground-bound
  frames share one downlink through `common/mux.py` (telemetry strictly above image chunks, bounded chunk size,
  token-bucket pacing). On the `direct` route the payload's chunks are paced by the same token bucket so the
  shared air time keeps headroom for the OBC's telemetry. The negotiation still happens (the OBC always knows who
  is transmitting). Measured gaps: `tests/perf/test_tm_gap.py`, docs/REPORT_OUTLINE.md.

Verified by: `tests/unit/test_arbiter.py`, `tests/unit/test_payload.py::test_uploader_needs_grant_and_releases`,
`tests/integration/test_faults.py` (revoke, OBC restart, payload crash).
