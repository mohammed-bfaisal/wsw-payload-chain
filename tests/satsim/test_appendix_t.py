"""PLAN_00 Appendix T items that need satsim: T4 conformance, T5 sensitivity sweep, T8 fault rehearsal.

All on private twins / ephemeral ports; subprocesses start with CREATE_NO_WINDOW and are stopped by PID. TWIN data:
"This result is from the digital twin; it has not been measured on hardware."
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from payload_chain import sweep as S

pytestmark = pytest.mark.satsim
ROOT = Path(__file__).resolve().parents[2]
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _evidence_dir() -> Path:
    d = ROOT / ("docs/evidence" if os.environ.get("PC_WRITE_EVIDENCE") else "reports")
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_t4_conformance_imu_twin_inproc(tmp_path):
    """The ADCS twin source reads the BNO055: run satsim's conformance suite first (in-process twin)."""
    r = subprocess.run([sys.executable, "-m", "satsim", "conformance", "imu", "--driver", "twin", "--inproc",
                        "--n", "50", "--out", str(tmp_path)], capture_output=True, text=True, timeout=110,
                       creationflags=NOWIN)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    card = json.loads((tmp_path / "conformance_bno055_twin.json").read_text())
    assert card["passed"] and min(card["scores"].values()) >= 90
    (_evidence_dir() / "conformance_bno055_twin.json").write_text(
        json.dumps({"label": "TWIN", "scores": card["scores"], "passed": card["passed"], "driver": card["driver"],
                    "basis": "satsim conformance suite, twin driver, in-process (no real trace yet)"}, indent=1),
        encoding="utf-8")


def test_t5_sweep_quick():
    cases = S.sweep(profiles=("nominal", "worst"), seeds=(1,), grid={"chunk_size": (1024,), "nak_timeout_s": (0.6,)})
    assert all(c.sha_ok and c.tm_ok for c in cases) and {c.basis for c in cases} == {"satsim-profile"}
    assert cases[1].loss > cases[0].loss                                # worst profile is really worse


@pytest.mark.slow
def test_t5_full_sweep_choose_by_worst_case_and_mismatch():
    cases = S.sweep()
    print("\nTWIN-derived link profiles, SIMULATED transport (5 Hz TM):\n" + S.table(cases))
    params, worst = S.choose_worst_case(cases)
    mm = S.mismatch(cases)
    print(f"chosen by worst case: chunk_size={params[0]}, nak_timeout_s={params[1]} (worst downlink {worst:.2f} s)")
    print(f"profile mismatch: tuned on {mm['tuned_on']} {mm['tuned_params']}, on {mm['evaluated_on']}: "
          f"{mm['median_s_tuned']:.2f} s vs best {mm['median_s_best']:.2f} s -> x{mm['degradation']:.2f}")
    (_evidence_dir() / "twin_sensitivity.json").write_text(json.dumps(
        {"label": "TWIN link profiles, SIMULATED transport", "summary": S.summary(cases),
         "chosen": {"chunk_size": params[0], "nak_timeout_s": params[1], "worst_downlink_s": worst},
         "mismatch": mm, "cases": S.cases_json(cases)}, indent=1), encoding="utf-8")
    assert all(c.sha_ok for c in cases)
    assert all(c.tm_ok for c in cases if (c.chunk_size, c.nak_timeout_s) == params)
    assert mm["degradation"] >= 1.0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _listening(port: int, timeout: float) -> bool:
    """True once something listens on 127.0.0.1:port, checked by a failing bind (never by connecting: a probe
    session would reach the twin's link service and could take a capture job from the shared outbox)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                return True
        time.sleep(0.1)
    return False


def test_t8_faultproxy_rehearsal_payload_link():
    """Catalogue row for E3: `satsim faultproxy payload_link --delay-ms 200 --jitter-ms 100 --drop-after-s 20`
    (drop shortened to 3 s here). Through the proxy the job still arrives; after the forced drop the client
    reconnects and the next job arrives."""
    from payload_chain.satsim_io.link import PayloadLinkClient
    from payload_chain.satsim_io.twin import PrivateTwin

    pt = PrivateTwin()
    lp = _free_port()
    proxy = subprocess.Popen([sys.executable, "-m", "satsim", "faultproxy", f"127.0.0.1:{pt.srv.port}",
                              "--listen", f"127.0.0.1:{lp}", "--delay-ms", "200", "--jitter-ms", "100",
                              "--drop-after-s", "3", "--duration", "40"], creationflags=NOWIN,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    c = PayloadLinkClient("127.0.0.1", lp, "via-faultproxy")
    try:
        assert _listening(lp, 30), "faultproxy did not start listening"     # no session opened by this check
        c.start()
        assert c.wait_connected(5)
        time.sleep(0.3)
        t0 = time.monotonic()
        j1 = None
        for _ in range(3):                                   # the twin WiFi model may lose a job (~1 %)
            pt.capture_now()
            j1 = c.wait_job(4)
            if j1:
                break
        assert j1 is not None and j1.jpeg, f"lost {pt.srv.lost}, sent {pt.srv.sent}"
        assert time.monotonic() - t0 >= 0.1                  # delayed by the proxy, intact
        end = time.monotonic() + 15
        while c.drops == 0 and time.monotonic() < end:
            time.sleep(0.1)
        assert c.drops >= 1, "proxy did not drop the session"
        assert c.wait_connected(10)
        time.sleep(0.5)
        j2 = None
        for _ in range(3):
            pt.capture_now()
            j2 = c.wait_job(5, after_id=j1.id)
            if j2:
                break
        assert j2 is not None and j2.jpeg and j2.id > j1.id
    finally:
        c.stop()
        proxy.terminate()
        proxy.wait(10)
        pt.close()


def test_t8_wifi_roam_from_fault_catalogue():
    """`wifi_roam` from satsim's fault catalogue, activated on a private twin during a downlink: the payload link
    session drops, our client reconnects and the job requested after the roam is delivered."""
    from satsim.faults.catalogue import activate_extra
    from satsim.faults.library import FaultSpec

    from payload_chain.satsim_io.link import PayloadLinkClient
    from payload_chain.satsim_io.twin import PrivateTwin

    pt = PrivateTwin(roaming=True)
    pt.srv.link.mode = "periodic"
    pt.srv.link.handover_period_s = 1e9
    c = PayloadLinkClient(*pt.link_endpoint).start()
    try:
        assert c.wait_connected(5)
        assert activate_extra(pt.twin, FaultSpec("wifi_roam", "onboard", pt.now(), 1.0, {"gap_s": 1.0}))
        end = time.monotonic() + 15
        while c.drops == 0 and time.monotonic() < end:
            pt.run_for(0.1)
            time.sleep(0.05)
        assert c.drops >= 1
        while pt.srv.link.state == "ROAMING":
            pt.run_for(0.1)
        assert c.wait_connected(10)
        time.sleep(0.3)
        job = None
        for _ in range(3):
            pt.capture_now()
            job = c.wait_job(5)
            if job:
                break
        assert job is not None and job.jpeg
    finally:
        c.stop()
        pt.close()
