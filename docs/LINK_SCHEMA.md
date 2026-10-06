# wsw-satsim payload link (`payload_link`, port from config/satsim_endpoints.json; 7730 on the shared twin)

Recorded 2026-10-05 from a private e03 twin (satsim branch nasa-plan-16-satsim) by `PayloadLinkClient`
(`src/payload_chain/satsim_io/link.py`, which keeps the first 20 lines with the JPEG elided). TWIN data.

Transport: TCP, one JSON object per line (`\n`), UTF-8. The twin is the OBC side; the payload computer connects.

## Twin -> payload computer: capture job (sent when the twin executes TC(8,1) function 2)

```json
{"type": "capture", "id": 1, "t_exposure": 1.0, "utc": "2026-10-10T04:30:01+00:00", "source": "twin",
 "adcs": {"q": [0.99998403016917, 0.0009136393736518071, -0.0025775809859288584, 0.00494578062394949],
          "w_dps": [-0.21810461479205356, -0.2897437067817144, 0.8666106967389691], "mode": "nadir",
          "pointing_err_deg": 90.99165338920143},
 "target": null, "image_jpeg_b64": "<201496 base64 chars>",
 "camera": {"exposure_us": 4220.948034671747, "blur_px": 0.014172480458745506, "gsd_m": 811.2708295551039},
 "link": "ASSOCIATED_AP1"}
```

| Field | Type | Meaning / our use |
|---|---|---|
| type | "capture" | required |
| id | int | job counter (sent + lost + queued + 1) |
| t_exposure | float s | twin simulated time of the exposure (round 1: one twin step before the schedule's release time, E3-03; since satsim 7818249 equal to the release time) |
| utc | ISO string | twin UTC of the exposure |
| source | "twin" | provenance; we tag TWIN |
| adcs.q | 4 floats | attitude quaternion from the twin's attitude truth, scalar-first (w, x, y, z) as in satsim |
| adcs.w_dps | 3 floats | body rates, deg/s |
| adcs.mode | string | ADCS mode (nadir, ...) |
| adcs.pointing_err_deg | float | kept in `AdcsRecord.extra` |
| target | null or [lat, lon] | kept in `CaptureJob.extra` only if new keys appear |
| image_jpeg_b64 | base64 or null | the JPEG (about 150 kB; null when the twin has no camera) |
| camera | object | exposure_us, blur_px, gsd_m |
| link | string | WiFi state when sent (ASSOCIATED_APn) |

Unknown keys are kept in `CaptureJob.extra` and asserted empty by `tests/satsim/test_satsim_link.py` so a schema
change is noticed. Missing required keys raise `SchemaError` (counted in `schema_errors`, never silently dropped).

## Payload computer -> twin: status request

`{"type": "status"}` -> `{"type": "status", "link": "ASSOCIATED_AP1", "sent": 1, "lost": 0, "handovers": 0}`

## Link behaviour that matters to the chain

* WiFi roaming: at an access-point handover the twin closes the TCP session; jobs sent while ROAMING are lost
  (counted in `lost`). Our client reconnects with backoff 0.25 .. 4 s (`test_wifi_roam_reconnects_and_delivers`).
* Per-message delay = latency + MAC retries + jitter; loss follows RSSI. Profiles change `latency_s`,
  `jitter_s`, `loss` (`link.0`).
* What the link does NOT carry: time-tagged commands, channel negotiation, or a payload -> ground image
  downlink. See docs/SATSIM_REQUESTS.md (E3-01, E3-02); our chain does those itself.
  *Follow-up round (satsim 56364df):* time tags now reach the twin's own schedule as PUS (11,4) on
  `cltu_uplink` (d520265, `satsim_io/twin.py::CltuTimeTag`, camera `twin_mode: schedule`), and `payload_link`
  carries opt-in channel negotiation + downlink (fcbb4e8, MODEL): `channel_request` -> `channel_grant` /
  `channel_deny`, `downlink` -> `downlink_ack` / `downlink_nack`, `heartbeat`, `channel_release` ->
  `channel_release_ack`, `channel_status`, `channel_revoke` (client: `satsim_io/channel.py::TwinChannel`, which
  reconnects and re-requests after a roaming drop). Tests: tests/satsim/test_satsim_followup.py.
* One serve loop per TCP connection, all draining one shared outbox: a second client connected to
  `payload_link` (even a port probe through a proxy) competes for capture jobs. Connect exactly one payload
  computer; readiness checks must not open sessions.
