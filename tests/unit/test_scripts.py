"""Hardware-day helpers run without satsim: twin_vs_real table, sources CLI."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_twin_vs_real_reports_not_measured(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "twin_vs_real.py"),
                        str(ROOT / "docs" / "evidence" / "twin_ground_rx"), str(tmp_path / "real")],
                       capture_output=True, text=True, timeout=60, creationflags=NOWIN)
    assert r.returncode == 0, r.stderr
    assert "| quantity | twin | real | ratio | verdict |" in r.stdout and "NOT MEASURED" in r.stdout
    assert "twin: 3 image(s)" in r.stdout


def test_twin_vs_real_ratio(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import twin_vs_real as T

    twin = [{"duration_s": 1.0, "nak_rounds": 0, "sha256": "a", "sha256_sent": "a"}]
    real = [{"duration_s": 3.0, "nak_rounds": 2, "sha256": "a", "sha256_sent": "a"}]
    out = T.table(twin, real)
    assert "| downlink duration (s) | 1 | 3 | 3.00 | differs" in out
    assert "| SHA-256 match (fraction) | 1 | 1 | 1.00 | similar |" in out


def test_sources_cli(tmp_path):
    env = {"PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1", "SYSTEMROOT": __import__("os").environ.get(
        "SYSTEMROOT", "")}
    r = subprocess.run([sys.executable, "-m", "payload_chain", "sources", str(ROOT / "docs" / "evidence" /
                                                                             "twin_ground_rx")],
                       capture_output=True, text=True, timeout=60, creationflags=NOWIN, env=env)
    assert r.returncode == 0, r.stderr
    assert "| 1 | TWIN | SIMULATED | SIMULATED |" in r.stdout
