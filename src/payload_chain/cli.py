"""``python -m payload_chain <role|tool>``: run one of the three processes, the console, or the offline demo."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .common import config as C
from .common import logs
from .common.clock import RealClock
from .ground import console


def _cfg(a: argparse.Namespace) -> C.Config:
    cfg = C.load(a.config, a.profile, a.site)
    over: dict[str, Any] = {}
    for k in ("channel_mode", "image_route", "image_transport", "tm_rate_hz"):
        v = getattr(a, k, None)
        if v is not None:
            over[k] = v
    return cfg.replace(**over) if over else cfg


def _wait_forever(stop: threading.Event, run_s: float | None) -> None:
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: stop.set())
    end = None if run_s is None else time.monotonic() + run_s
    while not stop.is_set() and (end is None or time.monotonic() < end):
        stop.wait(0.2)


def _ready(role: str, ports: dict[str, int], run_dir: str | None) -> None:
    line = json.dumps({"role": role, "ready": True, "ports": ports})
    print(line, flush=True)
    if run_dir:
        Path(run_dir).mkdir(parents=True, exist_ok=True)
        (Path(run_dir) / f"{role}.ready.json").write_text(line, encoding="utf-8")


def cmd_obc(a: argparse.Namespace) -> int:
    from .obc.adcs_source import make_adcs
    from .runtime import ObcRuntime

    cfg = _cfg(a)
    logs.setup("obc", a.log_level, a.log_file)
    rt = ObcRuntime(cfg, make_adcs(cfg.site, C.REPO), a.state_dir or cfg.obc_state_dir, RealClock(a.clock_offset))
    rt.start()
    _ready("obc", rt.ports, a.run_dir)
    stop = threading.Event()
    try:
        _wait_forever(stop, a.run_s)
    finally:
        rt.stop()
    return 0


def cmd_payload(a: argparse.Namespace) -> int:
    from .payload.camera import make_camera
    from .runtime import PayloadRuntime

    cfg = _cfg(a)
    logs.setup("payload", a.log_level, a.log_file)
    rt = PayloadRuntime(cfg, make_camera(cfg.site, C.REPO), a.sd_dir or cfg.storage_dir, RealClock(a.clock_offset))
    rt.start()
    _ready("payload", {}, a.run_dir)
    stop = threading.Event()
    try:
        _wait_forever(stop, a.run_s)
    finally:
        rt.stop()
    return 0


def cmd_ground(a: argparse.Namespace) -> int:
    from .ground.web import WebView
    from .runtime import GroundRuntime

    cfg = _cfg(a)
    logs.setup("ground", a.log_level, a.log_file)
    rt = GroundRuntime(cfg, a.out_dir or cfg.ground_dir, RealClock(a.clock_offset)).start()
    web = WebView(rt, cfg.endpoints.bind_host, cfg.endpoints.ground_web_port).start() if a.web else None
    _ready("ground", {**rt.ports, "web": web.port if web else 0}, a.run_dir)
    stop = threading.Event()
    try:
        _wait_forever(stop, a.run_s)
    finally:
        if web:
            web.stop()
        rt.stop()
    return 0


def cmd_console(a: argparse.Namespace) -> int:
    cfg = C.load(a.config, a.profile, a.site)
    base = a.ground or f"http://{cfg.endpoints.ground_host}:{cfg.endpoints.ground_web_port}"
    if a.what == "status":
        st = console.get_state(base)
        print(json.dumps({k: st[k] for k in ("link", "tm_gap_max_s", "acks", "events", "images")}, indent=1,
                         default=str))
    tc = console.build_tc(a)
    r = console.post_tc(base, tc)
    print(json.dumps({"sent": tc, "reply": r}))
    return 0 if r.get("ok") else 1


def cmd_demo(a: argparse.Namespace) -> int:
    """Offline, deterministic: the whole chain in one process on a virtual clock (SIMULATED)."""
    import tempfile

    from .harness import Chain

    cfg = _cfg(a)
    with tempfile.TemporaryDirectory() as d:
        ch = Chain(cfg, d)
        ch.run(2.0)
        ch.tc("CAPTURE", rel_s=15)
        ch.run_until(lambda: bool(ch.ground.images or ch.ground.failed), 60)
        ch.run(3.0)
        img = ch.ground.latest_image()
        rel = ch.obc.releases[-1] if ch.obc.releases else {}
        print("SIMULATED (in-process harness, virtual clock)")
        print(f"time tag release error: {rel.get('err_s', float('nan')) * 1000:.3f} ms")
        if img:
            print(f"image {img['tid']}: {img['size']} bytes, sha256 {img['sha256'][:16]}..., matches sender: "
                  f"{img['sha256'] == img['sha256_sent']}, downlink {img['duration_s']:.2f} s")
            print(f"ADCS at exposure: q={[f'{x:.4f}' for x in img['adcs']['q']]}, dt={img['adcs_dt_s'] * 1000:.1f} ms")
        gaps = ch.ground.tm_gaps()
        print(f"max telemetry gap: {max(gaps):.3f} s at {cfg.chain.tm_rate_hz} Hz ({cfg.chain.channel_mode})")
        return 0 if img else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="payload-chain", description=__doc__)
    p.add_argument("--config", default=None)
    p.add_argument("--profile", default=None)
    p.add_argument("--site", default=None)
    sub = p.add_subparsers(dest="cmd", required=True)
    for role, fn in (("obc", cmd_obc), ("payload", cmd_payload), ("ground", cmd_ground)):
        r = sub.add_parser(role, help=f"run the {role} process")
        r.set_defaults(fn=fn)
        r.add_argument("--log-level", default="INFO")
        r.add_argument("--log-file", default=None)
        r.add_argument("--run-s", type=float, default=None, help="exit after this many seconds")
        r.add_argument("--run-dir", default=None, help="write <role>.ready.json here once listening")
        r.add_argument("--clock-offset", type=float, default=0.0, help="skew this process's clock (tests)")
        r.add_argument("--channel-mode", dest="channel_mode", choices=["exclusive", "dual"], default=None)
        r.add_argument("--image-route", dest="image_route", choices=["direct", "via_obc"], default=None)
        r.add_argument("--image-transport", dest="image_transport", choices=["tcp", "udp"], default=None)
        r.add_argument("--tm-rate", dest="tm_rate_hz", type=float, default=None)
        if role == "obc":
            r.add_argument("--state-dir", default=None)
        if role == "payload":
            r.add_argument("--sd-dir", default=None)
        if role == "ground":
            r.add_argument("--out-dir", default=None)
            r.add_argument("--web", action="store_true", help="serve the display on ground_web_port")
    console.add_parser(sub)
    sub.choices["console"].set_defaults(fn=cmd_console)
    d = sub.add_parser("demo", help="offline in-process run of the whole chain (SIMULATED)")
    d.set_defaults(fn=cmd_demo)
    d.add_argument("--channel-mode", dest="channel_mode", choices=["exclusive", "dual"], default=None)
    d.add_argument("--image-route", dest="image_route", choices=["direct", "via_obc"], default=None)
    _register_extra(sub)
    a = p.parse_args(argv)
    rc: int = a.fn(a)
    return rc


def _register_extra(sub: Any) -> None:
    """Hook for tools added by later tasks (perf table, satsim tools)."""
    try:
        from . import tools  # type: ignore[attr-defined,unused-ignore]
    except ImportError:
        return
    tools.register(sub)


if __name__ == "__main__":
    sys.exit(main())
