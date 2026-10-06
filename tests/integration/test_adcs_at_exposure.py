"""ADCS at exposure (challenge step 2 and 7): the payload receives the ADCS record sampled at the exposure
instant, stores it with the image, and the ground shows the image with exactly the same ADCS values."""

from __future__ import annotations

import json
import math

from payload_chain.common import config as C
from payload_chain.harness import Chain
from payload_chain.obc.adcs_source import AdcsRecord, SyntheticAdcs

TIMESTAMP_TOL_S = 0.010        # ADCS sample time vs exposure start (bus latency + scheduling)


def _angle_deg(q1, q2) -> float:
    d = abs(sum(a * b for a, b in zip(q1, q2, strict=True)))
    return math.degrees(2 * math.acos(min(1.0, d)))


def test_adcs_timestamp_matches_exposure_and_ground_shows_same_values(tmp_path):
    adcs = SyntheticAdcs(rate_dps=3.0, t0=1_000_000.0)
    ch = Chain(C.load(), tmp_path, adcs=adcs)
    ch.run(0.5)
    ch.tc("CAPTURE", rel_s=15)
    assert ch.run_until(lambda: bool(ch.ground.images), 40)
    img = ch.ground.latest_image()
    side = json.loads((tmp_path / "payload_sd" / "images" / img["name"].replace(".png", ".json")).read_text())
    released = ch.obc.releases[0]
    # 1. the record was sampled at the release instant (not when the TC arrived 15 s earlier)
    assert side["adcs"]["t"] == released["t_release"]
    # 2. its timestamp matches the exposure start
    assert 0.0 <= side["t_exposure"] - side["adcs"]["t"] <= TIMESTAMP_TOL_S
    assert img["adcs_dt_s"] == side["adcs_dt_s"]
    # 3. the ground received exactly the values stored on the card (displayed panel = /api/state images[-1].adcs)
    assert img["adcs"] == side["adcs"]
    assert img["t_exposure"] == side["t_exposure"]
    # 4. physically: attitude at the exposure instant differs from the sent record by rate * dt only
    truth = adcs.sample(side["t_exposure"])
    sent = AdcsRecord.from_dict(img["adcs"])
    assert _angle_deg(truth.q, sent.q) <= 3.0 * TIMESTAMP_TOL_S + 1e-9


def test_each_capture_gets_its_own_adcs_record(tmp_path):
    ch = Chain(C.load(), tmp_path)
    ch.run(0.5)
    ch.tc("CAPTURE", rel_s=2, cmd_number=1)
    ch.tc("CAPTURE", rel_s=6, cmd_number=2)
    assert ch.run_until(lambda: len(ch.ground.images) == 2, 40)
    a, b = ch.ground.images
    assert a["cmd_number"] == 1 and b["cmd_number"] == 2
    assert b["adcs"]["t"] - a["adcs"]["t"] > 3.9 and a["adcs"]["q"] != b["adcs"]["q"]
    for im in (a, b):
        assert abs(im["t_exposure"] - im["adcs"]["t"]) <= TIMESTAMP_TOL_S
        assert im["adcs"]["source"] == "SIMULATED"
