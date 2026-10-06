"""Talking to the wsw-satsim twin (optional import).

* ``PrivateTwin``: the e03 scenario built in this process (event clock) with its payload-link service on an
  ephemeral port, so tests never touch the shared twin's ports or state.
* ``TwinClock``: our ``Clock`` protocol on the twin's simulated time (``sleep`` advances the twin).
* ``capture_tc`` / ``CltuTrigger``: TC(8,1) function 2 (capture now), executed in-process or sent as a CLTU to
  the twin's ``cltu_uplink`` port (used when OUR OBC holds the time tag and releases the capture itself).
* ``CltuTimeTag``: PUS (11,4) carrying TC(8,1)/2 with an absolute release time, sent as a CLTU: the twin's OWN
  onboard schedule holds the tag and releases the capture (satsim d520265, docs/SATSIM_REQUESTS.md E3-01). This
  replaced the round-1 shim in which our OBC was the only place a time tag could live on the socket path.
"""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from typing import Any

APID = 100
SCID = 0x1A2
TC_CAPTURE = bytes([0x29, 8, 1, 2])        # PUS secondary header (v2, ack flags) + service 8,1 + function 2


def need_satsim() -> None:
    try:
        import satsim_client  # noqa: F401

        import satsim  # noqa: F401
    except ImportError as e:
        raise ImportError("satsim not installed: put ..\\wsw-satsim\\src on PYTHONPATH") from e


def satsim_root() -> Path:
    need_satsim()
    import satsim

    return Path(satsim.__file__).resolve().parents[2]


def satsim_commit() -> str:
    try:
        out = subprocess.run(["git", "-C", str(satsim_root()), "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


E03 = "e03_payload_chain.yaml"


class TwinClock:
    """Our Clock on the twin's simulated time. ``sleep`` advances the private twin."""

    def __init__(self, twin: Any, chunk: float = 0.05) -> None:
        self.twin, self.chunk = twin, chunk

    def now(self) -> float:
        return float(self.twin.now())

    def sleep(self, dt: float) -> None:
        if dt > 0:
            self.twin.run_for(dt, chunk=min(self.chunk, dt))


class PrivateTwin:
    """e03 twin built in this process; payload link served on 127.0.0.1:<ephemeral>."""

    def __init__(self, scenario: str | Path | None = None, profile: str | None = None, seed: int | None = None,
                 roaming: bool = False) -> None:
        need_satsim()
        import yaml
        from satsim.assembly import build_twin
        from satsim.links.servers import PayloadLinkService
        from satsim.scenario.runner import ScenarioRunner

        from satsim import profiles

        path = Path(scenario) if scenario else satsim_root() / "scenarios" / E03
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if seed is not None:
            doc.setdefault("twin", {})["seed"] = int(seed)
        self.scenario, self.profile = path.stem, profile or "nominal"
        self.seed = int(doc.get("twin", {}).get("seed", 0))
        runner = ScenarioRunner(doc, path.stem)
        self.twin = build_twin(runner.cfg)
        self.twin.step(0.0)
        self.applied: dict[str, str] = profiles.apply_post_build(self.twin, profile) if profile else {}
        self.srv = PayloadLinkService(self.twin, port=0)
        if not roaming:
            self.srv.link.mode = "periodic"
            self.srv.link.handover_period_s = 1e9
        for k, v in (getattr(self.twin, "link_profile", None) or {}).items():
            setattr(self.srv.link, k, v)
        self.onboard = self.twin.get("onboard")
        self.onboard.payload_link = self.srv
        self.srv.start()
        self.clock = TwinClock(self.twin)

    @property
    def link_endpoint(self) -> tuple[str, int]:
        return "127.0.0.1", int(self.srv.port)

    def link_params(self) -> dict[str, float]:
        lk = self.srv.link
        return {"latency_s": lk.latency_s, "jitter_s": lk.jitter_s, "loss": lk.loss}

    def now(self) -> float:
        return float(self.twin.now())

    def run_for(self, dt: float) -> None:
        self.twin.run_for(dt, chunk=min(0.05, dt))

    def capture_now(self) -> bool:
        """Execute TC(8,1) function 2 on the twin's onboard software (as the OBC would at release)."""
        return capture_tc_in_process(self.twin)

    def schedule_capture(self, release_time: float, request_id: int = 9001) -> str | None:
        """Put the capture in the twin's OWN onboard schedule (its time-tag queue). Returns a refusal or None."""
        from satsim.links.onboard import ScheduledTc

        def action() -> tuple[bool, str]:
            return capture_tc_in_process(self.twin), "TC(8,1) capture image"

        result: str | None = self.onboard.schedule_insert(ScheduledTc(request_id, release_time, action,
                                                                      "CAPTURE_IMAGE"), self.twin.now())
        return result

    def close(self) -> None:
        self.srv.stop()


def capture_tc_in_process(twin: Any) -> bool:
    from satsim.links import ccsds

    tc = ccsds.parse_pus_tc(ccsds.build_space_packet(APID, 50, TC_CAPTURE, tc=True))
    out = twin.get("onboard").execute(tc)
    return any(p[7:9] == bytes([1, 7]) for p in out)          # TM(1,7): execution completed


class CltuTrigger:
    """Send TC(8,1)/2 as a CLTU to the twin's spacecraft receiver (``cltu_uplink`` from the endpoints file)."""

    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port
        self.seq = 0

    def _send(self, app_data: bytes) -> dict[str, Any]:
        need_satsim()
        from satsim.links import ccsds

        self.seq = (self.seq + 1) & 0xFF
        pkt = ccsds.build_space_packet(APID, self.seq, app_data, tc=True)
        cltu = ccsds.build_cltu(ccsds.build_tc_frame(SCID, 0, self.seq, pkt))
        with socket.create_connection((self.host, self.port), timeout=5.0) as s, s.makefile("rb") as f:
            s.sendall(cltu)
            reply: dict[str, Any] = json.loads(f.readline() or b"{}")
            return reply

    def __call__(self) -> dict[str, Any]:
        return self._send(TC_CAPTURE)


def time_tag_app_data(release_s: float, inner_seq: int = 1) -> bytes:
    """PUS secondary header + (11,4) application data: N=1, CUC(4+2) release time (twin s), TC(8,1)/2 packet.

    Same layout as satsim's ``links/time_tag.py::build_11_4`` (re-implemented here so the bytes we send are ours
    and checked against theirs in tests/satsim/test_satsim_followup.py)."""
    import struct

    need_satsim()
    from satsim.links import ccsds

    inner = ccsds.build_space_packet(APID, inner_seq & 0x3FFF, TC_CAPTURE, tc=True)
    coarse = int(release_s)
    fine = int(round((release_s - coarse) * 65536)) & 0xFFFF
    if fine == 0 and release_s - coarse > 0.5:               # rounding carried into the next second
        coarse += 1
    return bytes([0x29, 11, 4, 1]) + struct.pack(">IH", coarse, fine) + inner


class CltuTimeTag(CltuTrigger):
    """PUS (11,4)[TC(8,1)/2, release_s] as a CLTU: the twin's onboard schedule holds the time tag (E3-01).

    The release time is twin time (s). The twin answers with the receiver's verdict; acceptance or refusal of
    the (11,4) itself arrives as PUS service 1 TM on the twin's downlink (a tag in the past is refused there with
    "invalid time"). CUC fine time is 1/65536 s, so the tag is quantised to 15 us."""

    def schedule(self, release_s: float) -> dict[str, Any]:
        return self._send(time_tag_app_data(release_s, self.seq + 1))
