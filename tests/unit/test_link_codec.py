"""Payload-link codec (docs/LINK_SCHEMA.md) - no satsim needed."""

from __future__ import annotations

import base64

import pytest

from payload_chain.satsim_io.link import CaptureJob, SchemaError

JOB = {"type": "capture", "id": 3, "t_exposure": 12.5, "utc": "2026-10-10T04:30:12+00:00", "source": "twin",
       "adcs": {"q": [1.0, 0.0, 0.0, 0.0], "w_dps": [0.1, -0.2, 0.3], "mode": "nadir", "pointing_err_deg": 1.5},
       "target": None, "image_jpeg_b64": base64.b64encode(b"\xff\xd8jpeg\xff\xd9").decode(),
       "camera": {"exposure_us": 4000.0}, "link": "ASSOCIATED_AP1", "new_field": 7}


def test_decode_capture_job():
    j = CaptureJob.from_json(JOB)
    assert (j.id, j.t_exposure, j.jpeg, j.link) == (3, 12.5, b"\xff\xd8jpeg\xff\xd9", "ASSOCIATED_AP1")
    assert j.adcs.source == "TWIN" and j.adcs.t == 12.5 and j.adcs.extra == {"pointing_err_deg": 1.5}
    assert j.extra == {"new_field": 7}                       # unknown keys kept, not dropped silently
    again = CaptureJob.from_json(j.to_json())
    assert again.jpeg == j.jpeg and again.adcs.q == j.adcs.q


@pytest.mark.parametrize("bad", [{"type": "status"}, {k: v for k, v in JOB.items() if k != "adcs"},
                                 {**JOB, "adcs": {"q": [1, 0, 0, 0]}}])
def test_schema_errors(bad):
    with pytest.raises(SchemaError):
        CaptureJob.from_json(bad)


def test_job_without_jpeg():
    j = CaptureJob.from_json({**JOB, "image_jpeg_b64": None})
    assert j.jpeg is None
