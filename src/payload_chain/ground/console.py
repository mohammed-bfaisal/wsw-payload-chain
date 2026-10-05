"""Command console: sends TCs through the running ground process (its /api/tc), so the ground stays the single
owner of the uplink. Usage examples::

    python -m payload_chain console capture --in 15         # relative tag, resolved by the OBC on receipt
    python -m payload_chain console capture --at 1759650000 # absolute OBC time
    python -m payload_chain console cancel 3
    python -m payload_chain console reschedule 3 --in 30
    python -m payload_chain console status | ping | tm-rate 5 | pl pause|resume|stop
"""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from typing import Any


def post_tc(base: str, tc: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(base.rstrip("/") + "/api/tc", data=json.dumps(tc).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out: dict[str, Any] = json.loads(r.read())
            return out
    except urllib.error.HTTPError as e:
        out = json.loads(e.read() or b"{}")
        return out


def get_state(base: str, timeout: float = 5.0) -> dict[str, Any]:
    with urllib.request.urlopen(base.rstrip("/") + "/api/state", timeout=timeout) as r:
        out: dict[str, Any] = json.loads(r.read())
        return out


def build_tc(a: argparse.Namespace) -> dict[str, Any]:
    if a.what == "capture":
        tc: dict[str, Any] = {"op": "CAPTURE"}
        if a.at is not None:
            tc["abs_t"] = a.at
        else:
            tc["rel_s"] = a.in_s
        if a.force:
            tc["force"] = True
        return tc
    if a.what == "cancel":
        return {"op": "CANCEL", "cmd_number": a.n}
    if a.what == "reschedule":
        tc = {"op": "RESCHEDULE", "cmd_number": a.n}
        tc.update({"abs_t": a.at} if a.at is not None else {"rel_s": a.in_s})
        return tc
    if a.what == "tm-rate":
        return {"op": "SET_TM_RATE", "hz": a.hz}
    if a.what == "pl":
        return {"op": "PL", "action": a.action.upper()}
    return {"op": a.what.upper()}


def add_parser(sub: Any) -> None:
    p = sub.add_parser("console", help="send a command through the running ground process")
    p.add_argument("--ground", default=None, help="ground display URL (default from config)")
    s = p.add_subparsers(dest="what", required=True)
    c = s.add_parser("capture")
    c.add_argument("--in", dest="in_s", type=float, default=15.0, help="seconds from now (OBC clock)")
    c.add_argument("--at", type=float, default=None, help="absolute OBC time (s)")
    c.add_argument("--force", action="store_true")
    x = s.add_parser("cancel")
    x.add_argument("n", type=int)
    r = s.add_parser("reschedule")
    r.add_argument("n", type=int)
    r.add_argument("--in", dest="in_s", type=float, default=15.0)
    r.add_argument("--at", type=float, default=None)
    t = s.add_parser("tm-rate")
    t.add_argument("hz", type=float)
    pl = s.add_parser("pl")
    pl.add_argument("action", choices=["pause", "resume", "stop"])
    s.add_parser("status")
    s.add_parser("ping")
