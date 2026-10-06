"""Start the three processes on this machine, health-check each before starting the next, and stop them by PID.

    python scripts/run_demo.py                     # ports from config/chain.yaml, display on http://127.0.0.1:7844
    python scripts/run_demo.py --auto --ahead 15   # also command "image in 15 s", wait, print the result, exit
    python scripts/run_demo.py --ports auto        # free ports chosen now (tests; never collides with satsim)

Order: OBC (listens) -> ground (connects to OBC, listens for images, serves the display) -> payload (connects to
both). Each child writes <workdir>/<role>.ready.json once its sockets are up; the next one starts only after the
ready file exists AND its port answers. On Windows children start with CREATE_NO_WINDOW. Exit code 0 = image
received with matching SHA-256 (in --auto mode).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    """A port that is free for BOTH TCP and UDP right now (the downlink port is UDP in udp mode; Windows can
    refuse a UDP bind on a port that TCP accepted - WinError 10013 on excluded/reserved ranges)."""
    rng = random.Random()
    for _ in range(200):
        # random, outside the OS ephemeral range: Windows hands out ephemeral ports almost sequentially, so
        # consecutive picks can all land in adjacent excluded blocks (netsh ... excludedportrange)
        port = rng.randint(20000, 40000)
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                u.bind(("127.0.0.1", port))
        except OSError:
            continue
        return port
    raise RuntimeError("no port free for both TCP and UDP")


def port_answers(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def write_config(workdir: Path, profile: str, auto_ports: bool, overrides: dict) -> tuple[Path, dict]:
    doc = yaml.safe_load((ROOT / "config" / "chain.yaml").read_text(encoding="utf-8"))
    prof = doc["profiles"][profile]
    if auto_ports:
        prof["obc"].update(tmtc_port=free_port(), bus_port=free_port())
        prof["ground"].update(downlink_port=free_port(), web_port=free_port())
    doc["profile"] = profile
    doc.setdefault("chain", {}).update({k: v for k, v in overrides.items() if v is not None})
    doc["storage_dir"] = str(workdir / "payload_sd")
    doc["ground_dir"] = str(workdir / "ground_rx")
    doc["obc_state_dir"] = str(workdir / "obc_state")
    p = workdir / "chain.yaml"
    p.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    site = ROOT / "config" / "site.yaml"
    (workdir / "site.yaml").write_text(site.read_text(encoding="utf-8"), encoding="utf-8")
    return p, prof


def spawn(role: str, cfg: Path, workdir: Path, extra: list[str]) -> subprocess.Popen[bytes]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONUTF8", "1")
    cmd = [sys.executable, "-m", "payload_chain", "--config", str(cfg), role, "--run-dir", str(workdir),
           "--log-file", str(workdir / f"{role}.log"), *extra]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = open(workdir / f"{role}.stdout.txt", "wb")  # noqa: SIM115 - closed when the process is reaped
    return subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=out, stderr=subprocess.STDOUT, creationflags=flags)


def wait_ready(role: str, proc: subprocess.Popen[bytes], workdir: Path, host: str, port: int | None,
               timeout: float = 20.0) -> None:
    ready = workdir / f"{role}.ready.json"
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"{role} exited with {proc.returncode}; see {workdir / (role + '.log')}")
        if ready.exists() and (port is None or port_answers(host, port)):
            print(f"[demo] {role:<7} ready (pid {proc.pid})", flush=True)
            return
        time.sleep(0.1)
    raise TimeoutError(f"{role} not ready within {timeout:.0f} s; see {workdir / (role + '.log')}")


def stop_all(procs: list[subprocess.Popen[bytes]]) -> None:
    for p in reversed(procs):
        if p.poll() is None:
            p.terminate()
    for p in procs:
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(5)


def http_json(url: str, body: dict | None = None, timeout: float = 5.0) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},
                                 method="GET" if body is None else "POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="localhost")
    ap.add_argument("--ports", choices=["config", "auto"], default="config")
    ap.add_argument("--workdir", default=str(ROOT / "runtime" / "demo"))
    ap.add_argument("--auto", action="store_true", help="command one capture, wait for the image, exit")
    ap.add_argument("--ahead", type=float, default=15.0)
    ap.add_argument("--duration", type=float, default=None, help="interactive mode: stop after this many seconds")
    ap.add_argument("--channel-mode", choices=["exclusive", "dual"], default=None)
    ap.add_argument("--image-transport", choices=["tcp", "udp"], default=None)
    ap.add_argument("--tm-rate", type=float, default=None)
    a = ap.parse_args()
    workdir = Path(a.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    for f in workdir.glob("*.ready.json"):
        f.unlink()
    cfg, prof = write_config(workdir, a.profile, a.ports == "auto",
                             {"channel_mode": a.channel_mode, "image_transport": a.image_transport,
                              "tm_rate_hz": a.tm_rate})
    host = prof["obc"]["host"]
    web = f"http://{prof['ground']['host']}:{prof['ground']['web_port']}"
    procs: list[subprocess.Popen[bytes]] = []
    rc = 1
    try:
        procs.append(spawn("obc", cfg, workdir, []))
        wait_ready("obc", procs[-1], workdir, host, prof["obc"]["tmtc_port"])
        procs.append(spawn("ground", cfg, workdir, ["--web"]))
        wait_ready("ground", procs[-1], workdir, prof["ground"]["host"], prof["ground"]["web_port"])
        procs.append(spawn("payload", cfg, workdir, []))
        wait_ready("payload", procs[-1], workdir, host, None)
        print(f"[demo] all three up; ground display: {web}", flush=True)
        if not a.auto:
            end = None if a.duration is None else time.monotonic() + a.duration
            while end is None or time.monotonic() < end:
                if any(p.poll() is not None for p in procs):
                    print("[demo] a process exited; stopping", flush=True)
                    break
                time.sleep(0.5)
            return 0
        t_end = time.monotonic() + 10
        while time.monotonic() < t_end and not http_json(web + "/api/state")["tm"]:
            time.sleep(0.2)
        r = http_json(web + "/api/tc", {"op": "CAPTURE", "rel_s": a.ahead})
        print(f"[demo] sent CAPTURE in {a.ahead:.0f} s: {r}", flush=True)
        st: dict = {}
        t_end = time.monotonic() + a.ahead + 40
        while time.monotonic() < t_end:
            st = http_json(web + "/api/state")
            if st["images"] or st["failed"]:
                break
            time.sleep(0.25)
        time.sleep(1.0)
        st = http_json(web + "/api/state")
        if not st["images"]:
            print(f"[demo] FAILED: no image. events: {[e['text'] for e in st['events']]}", flush=True)
            return 1
        im = st["images"][-1]
        card = workdir / "payload_sd" / "images" / im["name"]
        ground = workdir / "ground_rx" / im["name"]
        sha_card = hashlib.sha256(card.read_bytes()).hexdigest()
        sha_ground = hashlib.sha256(ground.read_bytes()).hexdigest()
        rel = [x for x in st["acks"] if x.get("stage") == "released"]
        err = rel[-1]["err_s"] * 1000 if rel else float("nan")
        ok = sha_card == sha_ground == im["sha256"]
        print("[demo] LOCALHOST result (three processes, this machine):", flush=True)
        print(f"  release error {err:.2f} ms; exposure t {im['t_exposure']:.3f}; ADCS dt "
              f"{(im.get('adcs_dt_s') or 0) * 1000:.2f} ms; downlink {im['duration_s']:.2f} s; "
              f"NAK rounds {im['nak_rounds']}", flush=True)
        print(f"  SHA-256 card {sha_card[:16]}... ground {sha_ground[:16]}... match: {ok}", flush=True)
        print(f"  max TM gap (last 60 frames): {st['tm_gap_max_s']:.3f} s", flush=True)
        rc = 0 if ok else 1
        return rc
    finally:
        stop_all(procs)
        print("[demo] stopped all processes", flush=True)


if __name__ == "__main__":
    sys.exit(main())
