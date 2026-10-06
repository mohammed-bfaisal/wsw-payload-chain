"""docs/NASA_PROVENANCE.yaml follows the PLAN_00 schema; files and verifying tests exist; headers are present."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
KEYS = {"id", "experiment", "nasa_source", "licence", "role", "our_files", "summary", "adaptation", "verification",
        "status", "notes"}
ROLES = {"ORACLE", "DESIGN-REFERENCE", "PORTED-IDEA", "COPIED-WITH-NOTICE", "CITED-ONLY"}


def test_provenance_schema_files_tests_headers():
    entries = yaml.safe_load((ROOT / "docs" / "NASA_PROVENANCE.yaml").read_text(encoding="utf-8"))
    assert entries and len({e["id"] for e in entries}) == len(entries)
    for e in entries:
        assert KEYS <= set(e), e["id"]
        assert e["role"] in ROLES and e["status"] in {"used", "unavailable-locally", "rejected"}
        assert {"repo", "commit", "path", "symbol"} <= set(e["nasa_source"])
        for f in e["our_files"]:
            text = (ROOT / f).read_text(encoding="utf-8")
            if e["role"] in ("PORTED-IDEA", "DESIGN-REFERENCE") and f.endswith(("time_tag.py", "imaging_worker.py",
                                                                              "filexfer.py", "mux.py")):
                assert "NASA-INSPIRATION" in text and e["nasa_source"]["repo"] in text, (e["id"], f)
        for v in e["verification"]:
            path, _, name = v.partition("::")
            src = (ROOT / path).read_text(encoding="utf-8")
            assert f"def {name}(" in src, (e["id"], v)
