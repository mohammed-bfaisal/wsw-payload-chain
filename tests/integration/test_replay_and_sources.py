"""Appendix T3 + T7 without satsim: the committed golden twin dataset drives the chain through the ``replay``
drivers, and every dataset says which source produced it (TWIN / REPLAY / REAL / SIMULATED)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from payload_chain import provenance as P
from payload_chain.common import config as C
from payload_chain.harness import Chain
from payload_chain.obc.adcs_source import make_adcs
from payload_chain.payload.camera import CapturedImage, make_camera
from payload_chain.satsim_io.sources import load_jobs

GOLDEN = C.REPO / "fixtures" / "golden_e03"


def test_golden_dataset_is_small_and_has_provenance():
    size = sum(p.stat().st_size for p in GOLDEN.iterdir()) + (C.REPO / "fixtures" / "adcs_replay.csv").stat().st_size
    assert size < 1_000_000
    jobs, meta = load_jobs(GOLDEN)
    assert meta["source"] == "TWIN" and meta["scenario"] == "e03_payload_chain" and meta["seed"] == 31
    assert meta["satsim_commit"] and meta["profile"] == "nominal" and len(jobs) == meta["jobs"] == 3
    assert all(j.jpeg[:2] == b"\xff\xd8" and len(j.adcs.q) == 4 for j in jobs)
    assert all(abs(r["err_s"]) <= 0.0101 for r in meta["releases"])


def test_replay_drivers_run_the_chain_offline(tmp_path):
    site = {"camera": {"driver": "replay", "replay_dir": "fixtures/golden_e03"},
            "adcs": {"driver": "replay", "replay_dir": "fixtures/golden_e03"}}
    cam, adcs = make_camera(site, C.REPO), make_adcs(site, C.REPO)
    ch = Chain(C.load(), tmp_path, camera=cam, adcs=adcs)
    ch.run(0.3)
    ch.tc("CAPTURE", rel_s=1.0)
    assert ch.run_until(lambda: bool(ch.ground.images), 60)
    img = ch.ground.latest_image()
    jobs, _ = load_jobs(GOLDEN)
    assert img["sha256"] == hashlib.sha256(jobs[0].jpeg).hexdigest()          # the recorded twin JPEG, intact
    assert img["image_source"] == "REPLAY" and img["adcs"]["source"] == "REPLAY"
    assert img["adcs"]["q"] == jobs[0].adcs.q


def test_csv_adcs_replay_from_golden_csv():
    a = make_adcs({"adcs": {"driver": "csv", "csv_path": "fixtures/adcs_replay.csv"}}, C.REPO)
    r = a.sample(500.0)
    assert r.source == "REPLAY" and abs(sum(x * x for x in r.q) - 1) < 1e-4


class _LabelCamera:
    """Test double: a camera that only reports a given source label (never used outside this test)."""

    name = "label-double"

    def __init__(self, source: str) -> None:
        self.source = source

    def capture(self, t: float) -> CapturedImage:
        return CapturedImage(b"\xff\xd8" + self.source.encode() * 100 + b"\xff\xd9", "jpg", self.source, {})


@pytest.mark.parametrize("source", ["TWIN", "REPLAY", "REAL", "SIMULATED"])
def test_source_recorded_in_dataset_report(tmp_path, source):
    ch = Chain(C.load(), tmp_path, camera=_LabelCamera(source))
    ch.run(0.3)
    ch.tc("CAPTURE", rel_s=0.5)
    assert ch.run_until(lambda: bool(ch.ground.images), 30)
    side = P.load_ground_dir(tmp_path / "ground_rx")                 # what the ground wrote next to the image
    rows = P.dataset_rows(side)
    assert rows[0]["image_source"] == source and rows[0]["adcs_source"] == "SIMULATED"
    md = P.markdown(rows)
    assert source in md and ("digital twin" in md) == (rows[0]["label"] == "TWIN")


def test_headline_refuses_mixed_sources():
    rows = [{"label": "TWIN", "duration_s": 1.0}, {"label": "REAL", "duration_s": 2.0}]
    with pytest.raises(P.MixedSourcesError):
        P.headline(rows, "duration_s")
    assert P.headline(rows[:1], "duration_s") == ("TWIN", [1.0])
    assert P.label_of("TWIN", "TWIN") == "TWIN" and P.label_of("REAL", "SIMULATED") == "SIMULATED"


def test_algorithm_never_reads_truth():
    """T10: no module under src/ reads a truth sidecar (scoring code lives in tests and scripts only)."""
    src = Path(C.REPO / "src" / "payload_chain")
    for p in src.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        for needle in ("truth.json", "load_truth", "truth_extra", ".truth"):
            assert needle not in text or p.name == "record_golden.py", (p, needle)


def test_ground_sidecar_has_sources(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.run(0.3)
    ch.tc("CAPTURE", rel_s=0.5)
    assert ch.run_until(lambda: bool(ch.ground.images), 30)
    side = json.loads(next((tmp_path / "ground_rx").glob("*.json")).read_text())
    assert side["image_source"] == "SIMULATED" and side["adcs"]["source"] == "SIMULATED"
