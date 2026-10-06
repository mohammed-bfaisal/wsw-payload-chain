"""Three real OS processes on localhost (scripts/run_demo.py --auto): ground -> OBC -> payload -> image back with
matching SHA-256. Free ports are chosen at start, children start with CREATE_NO_WINDOW and are stopped by PID."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("extra", [[], ["--channel-mode", "exclusive", "--image-transport", "udp"]],
                         ids=["dual-tcp", "exclusive-udp"])
def test_three_processes_end_to_end(tmp_path, extra):
    cmd = [sys.executable, str(ROOT / "scripts" / "run_demo.py"), "--auto", "--ahead", "2", "--ports", "auto",
           "--workdir", str(tmp_path), "--tm-rate", "5", *extra]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out + "".join(p.read_text(errors="replace")[-2000:] for p in tmp_path.glob("*.log"))
    assert "match: True" in out and "stopped all processes" in out
    for role in ("obc", "ground", "payload"):
        assert (tmp_path / f"{role}.ready.json").exists()
