# Hardware day - wsw-payload-chain (PLAN_00 Appendix T6)

Goal: the same code runs on three real machines (OBC board, payload computer with camera, ground laptop) over the
tabletop WiFi. Nothing in `src/` changes. Run the steps in order; each has a pass condition.

## 1. Configuration (one line per item)

1. `config/chain.yaml`: `profile: hardware`; set `profiles.hardware.obc.host` to the OBC's IP and
   `profiles.hardware.ground.host` to the ground laptop's IP; `bind_host: 0.0.0.0`.
2. `config/site.yaml` on the payload computer: `camera.driver: libcamera` (Pi camera) or `opencv` (USB webcam).
3. `config/site.yaml` on the OBC: `adcs.driver: twin` with the satsim HAL site switched to `driver: real` for the
   BNO055 (`satsim_client.kit`), or `csv` to replay a recorded ADCS log during rehearsal.
4. Copy the same two files to all three machines (`git pull` on each).

## 2. Conformance before trusting the devices

5. On the OBC: `satsim conformance imu --driver real` (BNO055) and record the scorecard basis in the report.
6. On the payload computer: `python -c "from payload_chain.payload.camera import make_camera; from payload_chain.common.config import load; print(len(make_camera(load().site).capture(0).data))"` prints a byte count > 0.

## 3. Bring-up (each pass condition before the next)

7. OBC: `python -m payload_chain obc` -> prints `{"role": "obc", "ready": true, ...}`.
8. Ground laptop: `python -m payload_chain ground --web` -> ready; display at http://<ground-ip>:7844 shows
   `TMTC: connected` and moving plots.
9. Payload computer: `python -m payload_chain payload` -> ready; OBC log shows `obc-bus: peer connected`.

## 4. Headline runs (label REAL)

10. Display button "Image in 15 s" three times, 30 s apart. Pass: three images, "matches sender", release
    error < 30 ms (if the clocks are NTP-synced) and ADCS dt < 60 ms.
11. TM gap during transfer at 1, 2, 5 Hz: `python -m payload_chain console tm-rate 5`, capture, read the max TM gap
    pill; compare with tests/perf/test_tm_gap.py (SIMULATED/LOCALHOST) in the twin-vs-real table below.
12. Record: copy `runtime/ground_rx/*.json` (one sidecar per image, with sha256, durations, NAK rounds, ADCS) into
    `docs/evidence/real/`.

## 5. Twin vs real

13. `python scripts/twin_vs_real.py docs/evidence/twin_ground_rx docs/evidence/real` prints
    `quantity | twin | real | ratio | verdict` with NOT MEASURED in empty cells.
14. Re-run the T5 sweep with the measured link numbers (latency, jitter, loss from the real ground logs):
    `python -m payload_chain sweep --latency <s> --jitter <s> --loss <p>`.

## 6. The five things most likely to differ, and what to do

| # | Likely difference | What to do |
|---|---|---|
| 1 | Real WiFi throughput lower / burstier than the model (air 250 kB/s) | lower `chunk_rate_bps` (token bucket) until the TM gap at 5 Hz stays < 0.4 s; keep `channel_mode: dual` |
| 2 | Clocks of the three machines differ by seconds | use relative tags (`--in 15`, the default); absolute tags use the ground's telemetry offset estimate (shown as `obc_offset_s` in /api/state) |
| 3 | Camera capture takes 100 ms - 2 s (auto exposure) | measure `t_capture_end - t_exposure` in the sidecar; set `exposure_lead_s` if the exposure must start exactly on the tag |
| 4 | WiFi drops / AP roaming in the hall | the transfer resumes from the gaps (tested); if drops are long raise `grant_idle_s` and `transfer_timeout_s` |
| 5 | Windows firewall blocks inbound 7841-7844 on the ground laptop | allow python.exe on private networks, or run the ground on Linux; test with `Test-NetConnection <ip> -Port 7841` |
