# Twin tuning (PLAN_00 Appendix T) for wsw-payload-chain

This result is from the digital twin; it has not been measured on hardware. Link numbers are satsim's shipped
profiles (`link.0`: latency, jitter, loss); the transport they drive is our in-process harness (SIMULATED).

## T5 sensitivity sweep (4 profiles x 3 seeds x 9 hyperparameter settings = 108 runs, 5 Hz TM, 204 kB image)

Run: `python -m pytest -q -s tests/satsim/test_appendix_t.py -k full_sweep` (or `python -m payload_chain sweep`).
Evidence: docs/evidence/twin_sensitivity.json.

| profile | basis | loss | latency | median downlink | worst | spread | max TM gap (5 Hz) | all SHA ok |
|---|---|---|---|---|---|---|---|---|
| nominal | satsim-profile | 0.010 | 25 ms | 1.45 s | 1.51 s | 0.14 s | 0.214 s | True |
| quiet | satsim-profile | 0.005 | 12 ms | 1.38 s | 1.46 s | 0.12 s | 0.208 s | True |
| harsh | satsim-profile | 0.020 | 50 ms | 1.56 s | 2.49 s | 1.01 s | 0.225 s | True |
| worst | satsim-profile | 0.040 | 100 ms | 1.74 s | 2.97 s | 1.33 s | 0.254 s | True |

* Hyperparameters chosen by the WORST case over all profiles and seeds: `chunk_size = 1024`,
  `nak_timeout_s = 0.3` (worst downlink 1.77 s). The default `nak_timeout_s` was changed from 0.6 to 0.3 s.
* Profile mismatch: tuned on nominal -> (2048, 0.3); on the worst profile its median is 1.69 s, the same as the
  best setting for worst (x1.00 degradation). The choice is robust across these profiles.
* Sensitive to: packet loss and jitter (they add NAK rounds; worst-case downlink doubles from quiet to worst).
* Not sensitive to: the TM gap during transfer (0.21-0.25 s at 5 Hz, target < 0.40 s, met on every run) and the
  time-tag release (driven by the OBC clock, not the link).
* Not covered by the profiles: RSSI-driven roaming outages (tested separately in T8) and real 802.11 airtime
  contention (our harness models a 250 kB/s shared air; NOT MEASURED on WiFi).

## T4 conformance

`satsim conformance imu --driver twin --inproc`: passed, scores protocol/units/statistics/timing/faults/physics =
100 each (docs/evidence/conformance_bno055_twin.json, written with PC_WRITE_EVIDENCE=1). Basis: satsim's
conformance suite against its twin driver; no real trace yet (calibrate-on-hardware-day pending). Used only by the
optional `adcs.driver: twin` (BNO055) source.

## T8 fault rehearsal (satsim fault catalogue, docs/FAULTS_BY_EXPERIMENT.md row E3)

| Fault | How | Result |
|---|---|---|
| `wifi_roam` | `satsim.faults.catalogue.activate_extra` on a private twin | session dropped, client reconnected, next job delivered |
| roaming (periodic handovers) | WifiLink periodic mode, 1 s period | same |
| `payload_link --delay-ms 200 --jitter-ms 100 --drop-after-s 20` | `satsim faultproxy` subprocess (drop shortened to 3 s) | job delayed but intact; after the reset the client reconnected and the next job arrived |
| job lost by the WiFi model (loss ~1 %) | observed while testing | capture re-triggered (max 3); reported if all fail |
| `link_outage`, `camera_exposure`, `camera_frame_drop` | not rehearsed on the twin | covered by our own harness faults (outage, loss, crash); twin-side NOT MEASURED |

## T9 circularity

The twin's payload link was not built from or checked against this repo, so agreement here tests our client
against satsim's link service (a wiring test). It does not validate the twin's WiFi model or camera, which only
real-hardware runs can (docs/HARDWARE_DAY_wsw-payload-chain.md, `scripts/twin_vs_real.py`).

## T10 truth

The e03 truth (`payload_time_tag`) is read only by satsim's own check; `tests/integration/test_replay_and_sources.py::
test_algorithm_never_reads_truth` fails if any module under `src/` reads a truth sidecar. (`satsim dataset record`
on e03 currently writes no time-tag truth: SATSIM_REQUESTS E3-05.)
