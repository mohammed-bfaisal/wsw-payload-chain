# Report outline - Experiment 3, establishing the payload chain (Plan 03 task 3.9)

Every number below is copied from a file in this repo and keeps its label. Labels:

- **SIMULATED** - our in-process harness on a virtual clock (air model, faults); no real network.
- **LOCALHOST** - three real processes on one Windows laptop, real clock, loopback sockets. Not WiFi.
- **TWIN** - data or link from the wsw-satsim digital twin. *This result is from the digital twin; it has not been
  measured on hardware.*
- **MODEL** - a figure computed by the twin's opt-in channel model (E3-02), not by our chain.
- **NOT MEASURED** - no run exists yet; nothing is claimed.

No number in this outline was measured on real WiFi or on the three real machines. Every headline stays labelled
SIMULATED / LOCALHOST / TWIN until the hardware-day run (docs/HARDWARE_DAY_wsw-payload-chain.md) replaces it.
Sources are never mixed in one headline (PLAN_00 T3).

## 1. Challenge and KPIs

Challenge steps 1-7 plus bonus step 8 (dual communication) of WSW_2026 Experiment 3. KPIs: (a) image streamed to the
ground station and displayed on the laptop; (b) image plus telemetry displayed together without disrupting telemetry.

| KPI | Result | Label | Evidence |
|---|---|---|---|
| Image reaches ground bit-identical (SHA-256) | match in every TM-gap run (`sha_ok: true`, 12 of 12 SIMULATED, 6 of 6 LOCALHOST) | SIMULATED, LOCALHOST | docs/evidence/tm_gap_simulated.json, docs/evidence/tm_gap_localhost.json |
| Twin JPEG through the chain to ground | 3 of 3 images COMPLETE, SHA-256 match, 151 099-151 141 B, 0 NAK rounds | TWIN image, SIMULATED chain | docs/evidence/twin_ground_rx/IMG_0000{1,2,3}.json |
| Telemetry not disrupted during transfer (target max gap < 2x period) | `dual`: max gap 1.00-1.03x period at 1/2/5 Hz, target met | SIMULATED, LOCALHOST | section 4 |
| Image + telemetry displayed on the laptop | display checked in headless Edge (light/dark) during task 3.8 | LOCALHOST | docs/NASA_PLAN_PROGRESS.md row 3.8 |
| Same, on three machines over WiFi | NOT MEASURED | - | docs/DEMO_SCRIPT.md "Hardware day" |

## 2. Architecture

Three processes (`ground`, `obc`, `payload`) plus `common` (framing with header version/type/sequence/timestamp and
CRC-32, clocks, mux, chunked transfer), sub-packages of `payload_chain` (docs/PLAN_ADAPTATIONS.md row 3.1). Channel
negotiation state machine: docs/CHANNEL_NEGOTIATION.md. Moving from localhost to three machines changes only
`config/chain.yaml` (profile `hardware`) and `config/site.yaml` (camera, ADCS driver): docs/DEMO_SCRIPT.md table
"Hardware day: what changes".

## 3. Time-tagged capture ("image at now+15 s") and ADCS at exposure

| Quantity | Value | Label | Evidence |
|---|---|---|---|
| Release error, virtual clock | within 1 step (1 ms) | SIMULATED | docs/NASA_PLAN_PROGRESS.md row 3.4 |
| Release error, 5 trials x 15 s | median 2.65 ms, min 0.32 ms, max 14.27 ms (tolerance 30 ms) | LOCALHOST | docs/evidence/time_tag_trials.json |
| Exposure error vs tag, 5 trials | median 4.65 ms, min 2.43 ms, max 18.32 ms (tolerance 60 ms) | LOCALHOST | docs/evidence/time_tag_trials.json |
| ADCS sample to exposure, 5 trials | median 2.01 ms, min 1.90 ms, max 4.06 ms | LOCALHOST | docs/evidence/time_tag_trials.json |
| Single run (three runtimes) | release 0.16 ms, exposure 2.05 ms, ADCS-to-exposure 1.89 ms | LOCALHOST | docs/evidence/time_tag_localhost.json |
| ADCS-to-exposure, virtual clock | 1 ms (`adcs_dt_s` 0.001 on each twin image) | SIMULATED | docs/evidence/twin_ground_rx/IMG_0000{1,2,3}.json |
| Twin release of now+15 s | 0.0 ms after tag (step 10 ms); job t_exposure 15.00 (tag 15.00) | TWIN | docs/evidence/satsim_all_repos_e3.json |
| (11,4) time tag released by the twin schedule | job t_exposure == tag within 10 ms | TWIN | docs/SATSIM_REQUESTS.md follow-up row E3-01 |
| Twin t_exposure tolerance (E3-03 fix) | 20.1 ms -> 10.1 ms | TWIN | docs/SATSIM_REQUESTS.md follow-up row E3-03 |
| Release / exposure error on the real OBC and payload boards | NOT MEASURED | - | - |

Behaviour tested (not numbers): skip-if-past, cancel, reschedule, skewed OBC clock (+100 s); ground ADCS values equal
the card sidecar (docs/NASA_PLAN_PROGRESS.md rows 3.4, 3.5).

## 4. Dual stream: telemetry gap during an image transfer (bonus, step 8)

Max inter-arrival gap of telemetry frames at the ground; target during transfer < 2x the nominal period.

SIMULATED (docs/evidence/tm_gap_simulated.json):

| Config | 1 Hz during (ratio) | 2 Hz during (ratio) | 5 Hz during (ratio) | Target |
|---|---|---|---|---|
| exclusive (challenge steps 4-6, TM paused) | 1.382 s (1.38x) | 1.382 s (2.76x) | 1.382 s (6.91x) | n/a (TM paused by design) |
| dual, via OBC, FIFO, no pacing (baseline) | 1.000 s (1.00x) | 0.855 s (1.71x) | 0.855 s (4.28x) | not claimed |
| dual, via OBC, priority mux + bucket | 1.001 s (1.00x) | 0.502 s (1.00x) | 0.203 s (1.02x) | met |
| dual, direct, payload bucket | 1.000 s (1.00x) | 0.503 s (1.01x) | 0.203 s (1.02x) | met |

LOCALHOST (docs/evidence/tm_gap_localhost.json):

| Config | 1 Hz during (ratio) | 2 Hz during (ratio) | 5 Hz during (ratio) | Target |
|---|---|---|---|---|
| exclusive, direct, payload bucket | 2.913 s (2.91x) | 2.275 s (4.55x) | 2.180 s (10.90x) | n/a (TM paused by design) |
| dual, direct, payload bucket | 1.010 s (1.01x) | 0.513 s (1.03x) | 0.206 s (1.03x) | met |

Transfer time per run: 1.38 s SIMULATED (mux/direct), 2.09-2.13 s LOCALHOST (same files).
Twin channel (E3-02): request -> grant, 6 x 500 kB downlink, HK (3,25) max delay < 1 s in dual mode - **MODEL**
(docs/SATSIM_REQUESTS.md follow-up row E3-02). TM gap on real 802.11 airtime: **NOT MEASURED**.

## 5. Robustness: faults and twin sensitivity

Fault injection (behaviour, SIMULATED + LOCALHOST; docs/NASA_PLAN_PROGRESS.md row 3.6): loss 10 % / 30 %,
duplication, reordering, mixed, via-OBC loss, WiFi outage, payload crash + resume, OBC restart (queue kept, skip
reported, mid-transfer), grant revoke; total loss and corrupt card reported cleanly; 22 tests, 3 repeat runs green.

Twin sensitivity sweep, 108 runs (4 profiles x 3 seeds x 9 settings), 5 Hz TM - label "TWIN link profiles,
SIMULATED transport" (docs/evidence/twin_sensitivity.json):

| Profile | Loss | Latency | Median downlink | Worst | Spread | Max TM gap | All SHA ok |
|---|---|---|---|---|---|---|---|
| quiet | 0.005 | 12.5 ms | 1.38 s | 1.46 s | 0.12 s | 0.208 s | true |
| nominal | 0.010 | 25 ms | 1.45 s | 1.51 s | 0.14 s | 0.214 s | true |
| harsh | 0.020 | 50 ms | 1.56 s | 2.49 s | 1.01 s | 0.225 s | true |
| worst | 0.040 | 100 ms | 1.74 s | 2.97 s | 1.33 s | 0.254 s | true |

Chosen by worst case: chunk 1024 B, NAK timeout 0.3 s (worst downlink 1.77 s). Profile mismatch (tuned on nominal,
evaluated on worst): median 1.69 s tuned vs 1.69 s best, degradation x1.00. Same file.
RSSI roaming outages: rehearsed on the twin (reconnect + re-request, docs/SATSIM_REQUESTS.md follow-up row E3-02);
duration numbers NOT MEASURED.

## 6. Satsim connection (twin)

| Item | Result | Label | Evidence |
|---|---|---|---|
| satsim all_repos row E3 | PASS: job 1 decoded (151 653 B JPEG, ADCS q+w); chain 151 653 B to ground, SHA-256 match; wall 4.34 s | TWIN (private twin, satsim 33b1c46) | docs/evidence/satsim_all_repos_e3.json |
| BNO055 conformance (twin driver) | protocol/units/statistics/timing/faults/physics = 100 each, passed; basis: satsim conformance suite, no real trace yet | TWIN | docs/evidence/conformance_bno055_twin.json |
| Twin camera MJPEG (E3-04) | stream off -> no frame; `camera_stream on` -> 3 frames in 0.56 s | TWIN | docs/SATSIM_REQUESTS.md follow-up row E3-04 |
| Golden dataset (E3-05) | `scenario_passed: true`; t_release 20.0 == job_t_exposure 20.0; 458 943 B | TWIN | docs/SATSIM_REQUESTS.md follow-up row E3-05 |
| Same checks against real hardware | NOT MEASURED | - | - |

Circularity (T9): the twin's payload link was not built from this repo, so agreement is a wiring test of our client
against satsim's link service, not validation of the twin's WiFi or camera model.

## 7. NASA provenance

Eight entries in docs/NASA_PROVENANCE.yaml (all design references; no NASA code copied), checked by
tests/unit/test_provenance.py:

| id | NASA source | Role | Used for |
|---|---|---|---|
| P-payload-chain-01 | nasa/SCA `sca_child.c` | PORTED-IDEA | time-tag release policy |
| P-payload-chain-02 | nasa-itc/SC `sc_atsrq.c`, `sc_ats1.c` | PORTED-IDEA | ATS entry layout, skip-if-past |
| P-payload-chain-03 | nasa-itc/arducam `cam_child.c` | PORTED-IDEA | imaging worker state machine |
| P-payload-chain-04 | NASA-AMMOS/AIT-DSN cfdp | DESIGN-REFERENCE | Metadata/FileData/EOF idea |
| P-payload-chain-05 | nasa/CF `cf_chunk.c`, `cf_cfdp_r.c` | PORTED-IDEA | gap list + NAK |
| P-payload-chain-06 | nasa/fprime `ComQueue` | PORTED-IDEA | priority mux |
| P-payload-chain-07 | nasa-itc/cfdp | CITED-ONLY (rejected) | pattern avoided |
| P-payload-chain-08 | fprime-amsat-reference | CITED-ONLY (rejected) | not used |

The transfer is "CFDP-inspired chunked transfer"; no CFDP compliance is claimed.

## 8. Verification

From docs/NASA_PLAN_PROGRESS.md: round 1 full suite 122 passed; without satsim (`-m "not slow"`) 108 passed,
11 skipped; satsim follow-up round 127 passed, 1 skipped (shared twin absent), 128/128 with a twin started by the
worker; ruff and mypy --strict clean. Demo from a clean clone: three processes, SHA-256 match.

## 9. Not measured / open

- Everything on real WiFi and the three real machines (time tag, TM gap, transfer time, roaming): NOT MEASURED.
- Real camera (libcamera / OpenCV) and real BNO055 ADCS: NOT MEASURED.
- Twin-side `link_outage`, `camera_exposure`, `camera_frame_drop` faults: NOT MEASURED (own harness only).
- Hardware-day procedure: docs/HARDWARE_DAY_wsw-payload-chain.md; demo: docs/DEMO_SCRIPT.md.
