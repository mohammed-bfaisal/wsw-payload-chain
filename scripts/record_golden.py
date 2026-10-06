"""Record the committed golden replay dataset (PLAN_00 Appendix T7) from a private e03 twin.

    python scripts/record_golden.py --out fixtures/golden_e03 --jobs 3

Our OBC time-tag queue runs on the twin's clock: captures at now+15 s, +17 s, +19 s are released and TC(8,1)/2
executed on the twin; each capture job (JPEG + ADCS at exposure) is read from the payload link as the payload
computer would. Written: jobs.jsonl (no base64; one JPEG file per job), job_NNN.jpg, dataset.json (provenance:
source TWIN, satsim version + commit, scenario, seed, profile, release errors), and fixtures/adcs_replay.csv
(the twin's ADCS state at 2 Hz for the CSV driver). Total size is checked to stay under 1 MB.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from payload_chain.obc.scheduler import TimeTagQueue  # noqa: E402
from payload_chain.satsim_io.link import PayloadLinkClient  # noqa: E402
from payload_chain.satsim_io.twin import PrivateTwin, satsim_commit  # noqa: E402

LIMIT = 1_000_000


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "fixtures" / "golden_e03"))
    ap.add_argument("--csv", default=str(ROOT / "fixtures" / "adcs_replay.csv"))
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--satsim-record", default=None,
                    help="directory written by `satsim dataset record --scenario e03_payload_chain.yaml` (E3-05, "
                         "satsim 7818249): its truth.json payload_time_tag block is copied into dataset.json")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    import satsim

    pt = PrivateTwin(profile=a.profile)
    client = PayloadLinkClient(*pt.link_endpoint).start()
    client.wait_connected(5)
    q = TimeTagQueue()
    t0 = pt.now()
    for i in range(a.jobs):
        q.insert({"op": "CAPTURE"}, {"abs_t": t0 + 15.0 + 2.0 * i}, t0, cmd_number=i + 1)
    rows, adcs_rows, releases = [], [], []
    t_csv = t0
    while len(releases) < a.jobs and pt.now() < t0 + 15.0 + 2.0 * a.jobs + 2.0:
        pt.run_for(0.01)
        if pt.now() >= t_csv:
            tr = pt.twin.get("attitude").truth
            adcs_rows.append([round(pt.now() - t0, 3), *[round(float(x), 6) for x in tr.q],
                              *[round(float(x) * 57.29577951308232, 5) for x in tr.w_b], tr.mode])
            t_csv += 0.5
        for e in q.poll(pt.now()):
            pt.capture_now()
            releases.append({"cmd_number": e.cmd_number, "t_tag": e.time_tag, "t_release": e.t_released,
                             "err_s": (e.t_released or 0) - e.time_tag})
    for i in range(a.jobs):
        job = client.wait_job(10)
        if job is None or job.jpeg is None:
            raise SystemExit(f"job {i + 1} missing")
        name = f"job_{job.id:03d}.jpg"
        (out / name).write_bytes(job.jpeg)
        rec = job.to_json()
        rec.pop("image_jpeg_b64")
        rec["jpeg_file"] = name
        rows.append(rec)
    client.stop()
    pt.close()
    (out / "jobs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    meta = {"schema": "wsw-payload-chain-golden-v1", "source": "TWIN",
            "sentence": "This result is from the digital twin; it has not been measured on hardware.",
            "satsim_version": satsim.__version__, "satsim_commit": satsim_commit(), "scenario": pt.scenario,
            "seed": pt.seed, "profile": pt.profile, "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "recorder": "scripts/record_golden.py", "jobs": len(rows), "releases": releases,
            "notes": "jobs read from the twin's payload_link as the payload computer; ADCS = twin attitude state"}
    if a.satsim_record:
        truth = json.loads((Path(a.satsim_record) / "truth.json").read_text(encoding="utf-8"))
        rec = json.loads((Path(a.satsim_record) / "dataset.json").read_text(encoding="utf-8"))
        meta["satsim_dataset_record"] = {
            "command": "satsim dataset record --scenario scenarios/e03_payload_chain.yaml",
            "scenario_passed": rec.get("scenario_passed"), "output_hash": truth.get("output_hash"),
            "seed": truth.get("seed"), "payload_time_tag": truth.get("payload_time_tag"),
            "note": "satsim's own record has no capture jobs (no JPEG), so the jobs above come from this recorder; "
                    "this block is the twin's own time-tag truth for the same scenario (E3-05 fixed in 7818249)"}
    (out / "dataset.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    with open(a.csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["t", "qw", "qx", "qy", "qz", "wx_dps", "wy_dps", "wz_dps", "mode"])
        w.writerows(adcs_rows)
    size = sum(p.stat().st_size for p in out.iterdir()) + Path(a.csv).stat().st_size
    print(f"golden dataset: {len(rows)} jobs, {size} bytes (limit {LIMIT}); releases "
          f"{[round(r['err_s'] * 1000, 1) for r in releases]} ms after tag; TWIN")
    return 0 if size < LIMIT else 1


if __name__ == "__main__":
    sys.exit(main())
