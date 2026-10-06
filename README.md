# wsw-payload-chain - WSW 2026 Experiment 3: establishing the payload chain

Ground segment -> OBC (time-tagged "image in 15 s") -> payload computer (camera + memory card) -> channel
negotiation -> image back to the ground with the ADCS state at exposure, while telemetry keeps flowing (bonus).

Built as **three independent processes** (`ground`, `obc`, `payload`) that run on one laptop over localhost
today and on three machines over WiFi on hardware day by changing only `config/chain.yaml` (profile) and
`config/site.yaml` (camera / ADCS driver). No hardware is needed for any test.

All numbers produced so far are **SIMULATED** (in-process harness) or **LOCALHOST** (three processes on one
laptop) or **TWIN** (wsw-satsim digital twin); none is measured on real WiFi. See docs/REPORT_OUTLINE.md.

## Layout

| Path | What |
|---|---|
| `src/payload_chain/common` | framing (sync, length, version, type, sequence, timestamp, CRC-32), clock, config, logging, priority mux, CFDP-inspired chunked transfer |
| `src/payload_chain/obc` | time-tag queue (SCA/SC release policy), ADCS sources, channel arbiter, TM streamer, OBC core |
| `src/payload_chain/payload` | camera backends, imaging worker (arducam-style), SD-card storage, uploader, payload core |
| `src/payload_chain/ground` | chunk receiver, command console CLI, web display (image + ADCS + live TM plots), ground core |
| `src/payload_chain/satsim_io` | optional wsw-satsim adapters (payload link 7730 client, twin camera/ADCS, replay) |
| `src/payload_chain/satsim_seam.py` | `probe(twin)` hook for satsim's all-repos check |

## Quick start (localhost)

```powershell
$env:PYTHONPATH = "src"
python -m payload_chain obc                 # terminal 1
python -m payload_chain payload             # terminal 2
python -m payload_chain ground --web        # terminal 3, display on http://127.0.0.1:7844
python -m payload_chain console capture --in 15
# or all at once:
powershell -File scripts/run_demo.ps1
```

## Tests

```powershell
python -m pytest -q -p no:cacheprovider                      # everything (satsim tests skip without satsim)
python -m pytest -q -p no:cacheprovider -m "not slow"        # fast subset
python -m pytest -q -s tests/perf/test_tm_gap.py             # prints the telemetry-gap table
```

Licence: MIT. NASA material is used as design reference only; see docs/NASA_PROVENANCE.yaml.

## Digital twin (wsw-satsim), optional

With `..\wsw-satsim\src` on `PYTHONPATH` (ports from `config/satsim_endpoints.json`, made by
`satsim endpoints --write config/satsim_endpoints.json`):

```powershell
python -m payload_chain probe                  # satsim seam probe on a private e03 twin (TWIN)
python -m pytest -q tests/satsim               # link client, twin camera, time tag on twin clock, T4/T5/T8
python -m payload_chain sweep                  # T5 profile sweep (docs/TWIN_SENSITIVITY.md)
```

`config/site.yaml`: `camera.driver: twin` (twin's payload link; capture triggered by TC(8,1)/2 over the CLTU
uplink) or `replay` (committed golden twin dataset, no satsim needed); `adcs.driver: twin` (BNO055 via satsim's
HAL, read-only) or `replay` / `csv`. The whole suite passes without satsim: `PC_NO_SATSIM=1 python -m pytest -q`.
Twin needs that the twin lacks are in docs/SATSIM_REQUESTS.md (E3-01..05).

## Docs

docs/CHANNEL_NEGOTIATION.md, docs/LINK_SCHEMA.md, docs/DEMO_SCRIPT.md, docs/HARDWARE_DAY_wsw-payload-chain.md,
docs/TWIN_SENSITIVITY.md, docs/NASA_PROVENANCE.yaml, docs/NASA_PLAN_PROGRESS.md, docs/evidence/.
