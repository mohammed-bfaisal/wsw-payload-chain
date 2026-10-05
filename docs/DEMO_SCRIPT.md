# Demo script - Experiment 3, establishing the payload chain (5 minutes)

Everything below runs on one laptop today (LOCALHOST). On hardware day the same commands run on three machines;
only `config/chain.yaml` (profile `hardware`) and `config/site.yaml` (camera / ADCS driver) change - see the last
section and docs/HARDWARE_DAY_wsw-payload-chain.md.

Before the judges arrive (not timed): `git status` clean; `python -m pytest -q -m "not slow"` green; close anything
on ports 7841-7844.

| Time | Say | Do | They should see |
|---|---|---|---|
| 0:00-0:30 | "Three programs: ground station, on-board computer, payload computer. Today they talk over localhost; on hardware day over WiFi, by changing one config file." | `powershell -ExecutionPolicy Bypass -File scripts\run_demo.ps1` (or `sh scripts/run_demo.sh`) | three `[demo] ... ready (pid N)` lines; the browser opens the ground display on http://127.0.0.1:7844 |
| 0:30-1:00 | "Telemetry is live: body rates and attitude from the ADCS source, labelled with where it comes from." | point at the two plots and the source line under them | plots moving at 2 Hz; "ADCS source: SIMULATED" (TWIN or REAL when connected) |
| 1:00-1:30 | "Step 1: the ground commands the OBC to image 15 seconds from now." | click **Image in 15 s** (or `python -m payload_chain console capture --in 15`) | ack list: `CAPTURE accepted #1` with the time tag |
| 1:30-1:50 | "Step 2: the OBC holds the command in its time-tag queue - NASA SCA / SC style: skip if late, chunked interruptible wait." | wait | at T+15 s: `CAPTURE released #1 release error x ms` |
| 1:50-2:20 | "Steps 3-6: payload takes the image, stores it on its card, asks the OBC for the channel, sends it in numbered chunks with offsets and a CRC, gives the channel back." | point at events | `channel granted to payload`, `image 1 received ... sha256 ok`, `channel released; TMTC resumed` |
| 2:20-3:00 | "Step 7: image plus the ADCS state at the exposure instant - the same numbers the payload stored." | point at the image panel | image, SHA-256 "matches sender", exposure time, ADCS time (dt a few ms), quaternion, rates |
| 3:00-3:40 | "Bonus: telemetry did not stop during the transfer." | point at the max TM gap pill; then show the table: `python -m pytest -q -s tests/perf/test_tm_gap.py` | gap stays at the TM period in `dual`; the table shows `exclusive` (TM paused) vs `dual` |
| 3:40-4:30 | "Faults: we drop 30 % of the image packets, cut the WiFi, crash the payload mid-transfer - the image still arrives bit-identical." | `python -m pytest -q tests/integration/test_faults.py` | 22+ passed (SIMULATED + LOCALHOST) |
| 4:30-5:00 | "Same code against the digital twin of RESOLVE-IST-1: the twin's payload link delivers a JPEG + ADCS at exposure; satsim's own check passes." | `python -m pytest -q tests/satsim` (with `..\wsw-satsim\src` on PYTHONPATH) | passed; every number labelled TWIN |

Stop: Ctrl+C in the demo window (all three processes are stopped by PID).

Fallbacks: if a port is busy, `scripts\run_demo.ps1 -Ports auto` (free ports; the display URL is printed). If the
browser does not open, use the printed URL. Offline single-process version: `python -m payload_chain demo`.

## Hardware day: what changes

| Item | Today (localhost) | Hardware day |
|---|---|---|
| `config/chain.yaml` `profile` | `localhost` | `hardware` |
| OBC address (`profiles.hardware.obc.host`) | 127.0.0.1 | the OBC board's WiFi IP (placeholder 192.168.4.10) |
| Ground address (`profiles.hardware.ground.host`) | 127.0.0.1 | the ground laptop's IP (placeholder 192.168.4.2) |
| `bind_host` | 127.0.0.1 | 0.0.0.0 |
| `config/site.yaml` camera | `synthetic` | `libcamera` (Pi camera) or `opencv` (USB webcam) on the payload computer |
| `config/site.yaml` adcs | `synthetic` | the OBC's ADCS source (`twin` HAL driver set to `real`, or `csv` replay for rehearsal) |
| Start | `scripts/run_demo.ps1` | one command per machine: `python -m payload_chain obc` (OBC), `python -m payload_chain payload` (payload), `python -m payload_chain ground --web` (laptop) |
| Firewall | none | allow TCP 7841-7844 (and UDP 7843 if `image_transport: udp`) |
