"""Ground display: page, state API, TC post through the console helper, image served with its ADCS panel data."""

from __future__ import annotations

import hashlib
import time
import urllib.request

from payload_chain.ground import console
from payload_chain.ground.web import WebView

from .test_e2e import _start_sockets, _wait


def test_web_view_end_to_end(tmp_path):
    obc, ground, payload = _start_sockets(tmp_path, tm_rate_hz=5.0)
    web = WebView(ground, "127.0.0.1", 0).start()
    base = f"http://127.0.0.1:{web.port}"
    try:
        page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
        assert "Payload chain" in page and "No image received yet" in page     # empty state
        assert "http://" not in page.replace(base, "") and "https://" not in page  # nothing from the network
        _wait(lambda: len(ground.core.tm) >= 3, 5)
        st = console.get_state(base)
        assert st["link"]["tmtc"] and st["tm"] and st["tm"][-1]["adcs"]["source"] == "SIMULATED"
        r = console.post_tc(base, {"op": "CAPTURE", "rel_s": 0.5})
        assert r["ok"]
        bad = console.post_tc(base, {"op": "CAPTURE"})            # no tag: refused by the OBC, reported in an ack
        assert bad["ok"]                                            # the uplink accepted the frame ...
        assert _wait(lambda: bool(ground.core.images), 20)
        assert _wait(lambda: any(a.get("stage") == "rejected" for a in ground.core.acks), 5)   # ... the OBC did not
        st = console.get_state(base)
        im = st["images"][-1]
        assert im["adcs"]["q"] and im["t_exposure"] is not None and "data" not in im
        body = urllib.request.urlopen(f"{base}/api/image/{im['tid']}", timeout=5).read()
        assert hashlib.sha256(body).hexdigest() == im["sha256"]
    finally:
        web.stop()
        payload.stop()
        ground.stop()
        obc.stop()
        time.sleep(0.05)


def test_query_string_on_page_and_theme_override(tmp_path):
    """Regression: '/?theme=dark' must serve the page (it returned 404 before the path was split)."""
    from payload_chain.common import config as C
    from payload_chain.runtime import GroundRuntime

    cfg = C.load().replace(obc_tmtc_port=1, ground_downlink_port=0)     # no OBC: the page must still render
    ground = GroundRuntime(cfg, tmp_path).start()
    web = WebView(ground, "127.0.0.1", 0).start()
    try:
        for q in ("/?theme=dark", "/?theme=light", "/index.html?x=1"):
            page = urllib.request.urlopen(f"http://127.0.0.1:{web.port}{q}", timeout=5).read().decode()
            assert "data-theme" in page and "Payload chain" in page
        st = console.get_state(f"http://127.0.0.1:{web.port}")
        assert st["link"]["tmtc"] is False and st["images"] == []           # empty state, link shown as down
    finally:
        web.stop()
        ground.stop()
