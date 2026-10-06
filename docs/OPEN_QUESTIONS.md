# Open questions (PLAN_00 R4)

| # | Question | Default assumed |
|---|---|---|
| 1 | Hardware day: which payload camera (Pi camera via libcamera, or USB webcam)? | `camera.driver: libcamera` on a Raspberry Pi payload computer; `opencv` for a USB webcam |
| 2 | Will the OBC and the payload computer each have their own WiFi radio, or does the payload talk only to the OBC (wired) with the OBC's radio as the only link to ground? | both supported: `image_route: direct` (payload radio) or `via_obc` (one radio, priority mux) |
| 3 | Does the judging expect TM to stop during the image transfer (steps 4-6 literally) with the bonus shown separately, or TM never to stop? | `channel_mode: dual` (bonus) by default; `exclusive` demonstrates the literal steps |
| 4 | Clock sync on hardware day: is NTP available on the tabletop network? | no: relative tags (resolved by the OBC clock) by default; absolute tags use the ground's telemetry-based offset estimate |
| 5 | Shared twin camera stream (SATSIM_REQUESTS E3-04) | payload-link camera (`twin_mode: link`) is the twin camera path |
