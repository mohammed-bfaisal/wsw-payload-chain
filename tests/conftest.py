"""Shared fixtures. Every test runs without the satsim twin; satsim-dependent tests skip with a reason."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("PYTHONUTF8", "1")

# PC_NO_SATSIM=1 hides satsim even where it is installed (editable install on the dev laptop), to prove that the
# whole suite passes without it: `PC_NO_SATSIM=1 python -m pytest -q`.
if os.environ.get("PC_NO_SATSIM"):
    for _m in ("satsim", "satsim_client"):
        sys.modules[_m] = None  # type: ignore[assignment]   # import -> ImportError


@pytest.fixture
def cfg():
    from payload_chain.common import config as C

    return C.load()


def satsim_available() -> tuple[bool, str]:
    try:
        import satsim_client  # noqa: F401

        import satsim  # noqa: F401
    except ImportError:
        return False, "satsim not installed (put ..\\wsw-satsim\\src on PYTHONPATH)"
    return True, ""


def pytest_collection_modifyitems(config, items):
    ok, why = satsim_available()
    if ok:
        return
    skip = pytest.mark.skip(reason=why)
    for it in items:
        if "satsim" in it.keywords:
            it.add_marker(skip)
