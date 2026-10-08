"""Hardware day, one laptop: real ESP32-CAM + real ESP32/MPU9250 on two serial ports, chain over localhost.

    python scripts/hw_run.py ports
    python scripts/hw_run.py check --cam COM3 --imu COM4          # devices alone: photo + IMU stream
    python scripts/hw_run.py trials --cam COM3 --imu COM4 --trials 5 --ahead 15 --out results/hardware/real

Label of the numbers: the DEVICES are REAL, the ground<->OBC<->payload links are LOCALHOST (one laptop, no WiFi).
Nothing here measures WiFi. ``trials`` runs the full chain (ground -> OBC time tag -> payload camera -> image ->
ground) and keeps every received image, its sidecar JSON and a summary.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def cmd_ports(_: argparse.Namespace) -> int:
    import serial.tools.list_ports as lp

    ports = list(lp.comports())
    for p in ports:
        print(f"{p.device}\t{p.description}\t{p.hwid}")
    if not ports:
        print("no serial ports found")
    return 0 if ports else 1


def _angle_deg(q1: list[float], q2: list[float]) -> float:
    d = abs(sum(a * b for a, b in zip(q1, q2, strict=True)))
    return math.degrees(2 * math.acos(min(1.0, d)))


def check_camera(port: str, out: Path) -> dict[str, Any]:
    from payload_chain.payload.camera import SerialEsp32Camera

    cam = SerialEsp32Camera(port)
    rows = []
    for i in range(3):
        t0 = time.perf_counter()
        img = cam.capture(time.time())
        dt = (time.perf_counter() - t0) * 1000
        (out / f"check_cam_{i + 1}.jpg").write_bytes(img.data)
        rows.append({"bytes": len(img.data), "host_ms": round(dt, 1), "device_ms": img.meta["device_capture_ms"]})
        print(f"  photo {i + 1}: {len(img.data)} B, {dt:.0f} ms total, camera says {img.meta['device_capture_ms']} ms")
    return {"port": port, "photos": rows, "pass": all(r["bytes"] > 2000 for r in rows)}


def check_imu(port: str, seconds: float = 8.0) -> dict[str, Any]:
    from payload_chain.obc.mpu9250 import Mpu9250Adcs

    imu = Mpu9250Adcs(port)
    imu.start()
    time.sleep(1.5)
    print(f"  streaming for {seconds:.0f} s - HOLD STILL for 3 s, then TILT/ROTATE the board by hand")
    q0 = imu.sample(0.0).q
    t_end, n0, maxang, anorm = time.time() + seconds, imu.n_rows, 0.0, []
    still = None
    t_start = time.time()
    while time.time() < t_end:
        r = imu.sample(0.0)
        maxang = max(maxang, _angle_deg(q0, r.q))
        anorm.append(math.sqrt(sum(v * v for v in r.extra["accel_ms2"])))
        if still is None and time.time() - t_start > 3.0:
            still = _angle_deg(q0, r.q)
        time.sleep(0.02)
    rate = (imu.n_rows - n0) / seconds
    imu.close()
    res = {"port": port, "rows_per_s": round(rate, 1), "bad_rows": imu.n_bad,
           "accel_norm_median_ms2": round(statistics.median(anorm), 2), "drift_in_first_3s_deg": round(still or 0, 2),
           "max_rotation_seen_deg": round(maxang, 1)}
    res["pass"] = rate > 20 and 9.0 < res["accel_norm_median_ms2"] < 10.6 and maxang > 20 and imu.n_bad < 0.05 * imu.n_rows
    print("  ", res)
    return res


def cmd_check(a: argparse.Namespace) -> int:
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    res = {"camera": check_camera(a.cam, out), "imu": check_imu(a.imu)}
    (out / "device_check.json").write_text(json.dumps({"label": "REAL devices", **res}, indent=1), encoding="utf-8")
    ok = res["camera"]["pass"] and res["imu"]["pass"]
    print("DEVICE CHECK:", "PASS" if ok else "FAIL (read the numbers above)")
    return 0 if ok else 1


def cmd_trials(a: argparse.Namespace) -> int:
    from payload_chain.common import config as C
    from payload_chain.obc.mpu9250 import Mpu9250Adcs
    from payload_chain.payload.camera import SerialEsp32Camera
    from payload_chain.runtime import GroundRuntime, ObcRuntime, PayloadRuntime

    out = Path(a.out)
    (out / "images").mkdir(parents=True, exist_ok=True)
    cam, imu = SerialEsp32Camera(a.cam), Mpu9250Adcs(a.imu)
    imu.start()
    time.sleep(1.5)
    cam.capture(0.0)                                   # warm-up frame (auto exposure), not counted
    rows = []
    work = Path(tempfile.mkdtemp(prefix="e3hw_"))
    cfg = C.load().replace(obc_tmtc_port=0, obc_bus_port=0, ground_downlink_port=0)
    obc = ObcRuntime(cfg, imu, work / "obc").start()
    cfg = cfg.replace(obc_tmtc_port=obc.ports["tmtc"], obc_bus_port=obc.ports["bus"])
    ground = GroundRuntime(cfg, work / "g").start()
    cfg = cfg.replace(ground_downlink_port=ground.ports["downlink"])
    payload = PayloadRuntime(cfg, cam, work / "sd").start()
    try:
        ground.tmtc.wait_connected(5)
        time.sleep(0.5)
        for i in range(a.trials):
            n_cap, n_rel = len(payload.core.captures), len(obc.core.releases)
            n_img = len(list((work / "g").glob("*.json")))
            print(f"trial {i + 1}: image commanded for now + {a.ahead:.0f} s ... (rotate the IMU a little)", flush=True)
            ground.send_tc("CAPTURE", rel_s=a.ahead)
            end = time.monotonic() + a.ahead + 30
            while len(payload.core.captures) <= n_cap and time.monotonic() < end:
                time.sleep(0.01)
            if len(payload.core.captures) <= n_cap:
                print("  FAILED: no capture")
                rows.append({"ok": False})
                continue
            rel, cap = obc.core.releases[n_rel], payload.core.captures[n_cap]
            while len(list((work / "g").glob("*.json"))) <= n_img and time.monotonic() < end:
                time.sleep(0.1)
            time.sleep(0.5)
            row = {"ok": True, "release_err_ms": rel["err_s"] * 1000,
                   "exposure_err_ms": (cap["t_exposure"] - rel["t_tag"]) * 1000,
                   "adcs_to_exposure_ms": cap["adcs_dt_s"] * 1000}
            rows.append(row)
            print(f"  release {row['release_err_ms']:.1f} ms, exposure-tag {row['exposure_err_ms']:.1f} ms, "
                  f"ADCS->exposure {row['adcs_to_exposure_ms']:.1f} ms")
            time.sleep(2)
    finally:
        payload.stop()
        ground.stop()
        obc.stop()
        imu.close()
    for f in sorted(Path(work / "g").iterdir()):
        if f.is_file():
            shutil.copy2(f, out / "images" / f.name)
    good = [r for r in rows if r.get("ok")]
    summ = {k: {"median": statistics.median(r[k] for r in good), "max": max(r[k] for r in good),
                "min": min(r[k] for r in good)} for k in ("release_err_ms", "exposure_err_ms", "adcs_to_exposure_ms")} if good else {}
    doc = {"label": "REAL devices (ESP32-CAM, ESP32+MPU9250 over serial); links LOCALHOST (one laptop, no WiFi)",
           "host": platform.platform(), "cam_port": a.cam, "imu_port": a.imu, "ahead_s": a.ahead,
           "trials": rows, "summary": summ, "images_received": len(list((out / "images").glob("*.jp*g")))}
    (out / "hw_trials.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    print(json.dumps(summ, indent=1))
    print(f"images received: {doc['images_received']}/{a.trials}; saved in {out}")
    return 0 if len(good) == a.trials else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ports").set_defaults(fn=cmd_ports)
    for name, fn in (("check", cmd_check), ("trials", cmd_trials)):
        p = sub.add_parser(name)
        p.add_argument("--cam", required=True, help="serial port of the ESP32-CAM, e.g. COM3")
        p.add_argument("--imu", required=True, help="serial port of the ESP32 + MPU9250, e.g. COM4")
        p.add_argument("--out", default=str(ROOT / "results" / "hardware" / "real"))
        if name == "trials":
            p.add_argument("--trials", type=int, default=5)
            p.add_argument("--ahead", type=float, default=15.0)
        p.set_defaults(fn=fn)
    a = ap.parse_args()
    return int(a.fn(a))


if __name__ == "__main__":
    sys.exit(main())
