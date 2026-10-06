"""Telemetry gap before / during / after an image transfer at 1, 2 and 5 Hz (the E3 bonus criterion).

Run with ``-s`` to see the table:  python -m pytest -q -s tests/perf/test_tm_gap.py
SIMULATED rows: in-process harness with a shared 250 kB/s air channel. LOCALHOST rows (marked slow): the real
socket runtimes on this laptop. Results are written to reports/tm_gap.json (docs/evidence/ with PC_WRITE_EVIDENCE=1).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from payload_chain import perf

pytestmark = pytest.mark.perf
ROOT = Path(__file__).resolve().parents[2]


def _write(name: str, rows) -> None:
    d = ROOT / ("docs/evidence" if os.environ.get("PC_WRITE_EVIDENCE") else "reports")
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(perf.rows_json(rows), indent=1), encoding="utf-8")


def test_tm_gap_simulated_table():
    rows = perf.run_simulated()
    print("\n" + perf.table(rows))
    _write("tm_gap_simulated.json", rows)
    assert all(r.sha_ok for r in rows)
    by = {(r.config, r.rate_hz): r for r in rows}
    for name in ("dual, via OBC, priority mux + bucket", "dual, direct, payload bucket"):
        for hz in (1.0, 2.0, 5.0):
            assert by[(name, hz)].target_met, by[(name, hz)]       # the bonus: < 2 x period during transfer
    # the comparison rows behave as designed: exclusive pauses TM for the whole transfer ...
    for hz in (1.0, 2.0, 5.0):
        ex = by[("exclusive (challenge steps 4-6)", hz)]
        assert ex.during_s >= ex.transfer_s
    # ... and without the priority mux the 5 Hz telemetry misses the target
    assert by[("dual, via OBC, FIFO, no pacing (baseline)", 5.0)].during_s >= 2 * 0.2


@pytest.mark.slow
def test_tm_gap_localhost_table():
    rows = perf.run_localhost()
    print("\n" + perf.table(rows))
    _write("tm_gap_localhost.json", rows)
    assert all(r.sha_ok for r in rows)
    for r in rows:
        if r.config.startswith("dual"):
            assert r.target_met, r
        else:
            assert r.during_s >= min(r.transfer_s, r.period_s)
