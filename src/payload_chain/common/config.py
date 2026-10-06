"""Configuration: one YAML file, three roles, named profiles.

``config/chain.yaml`` has ``profiles`` (``localhost`` for one laptop, ``hardware`` for three machines on
WiFi) and ``chain`` (protocol knobs shared by all roles). Moving from one laptop to three machines changes only
the profile's host addresses (see docs/HARDWARE_DAY_wsw-payload-chain.md). Ports may be 0 in tests (ephemeral).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = REPO / "config" / "chain.yaml"


@dataclass
class Endpoints:
    obc_host: str = "127.0.0.1"
    obc_tmtc_port: int = 7841          # OBC listens; ground connects (TC up, TM down)
    obc_bus_port: int = 7842           # OBC listens; payload connects (capture commands, channel negotiation)
    ground_host: str = "127.0.0.1"
    ground_downlink_port: int = 7843   # ground listens for the payload's direct image downlink (tcp or udp)
    ground_web_port: int = 7844        # ground display (http)
    bind_host: str = "127.0.0.1"       # 0.0.0.0 on hardware day


@dataclass
class ChainParams:
    channel_mode: str = "dual"         # exclusive: TM paused while the payload holds the channel; dual: bonus
    image_route: str = "direct"        # direct: payload -> ground; via_obc: payload -> OBC mux -> ground
    image_transport: str = "tcp"       # tcp | udp (direct route)
    chunk_size: int = 1024             # bytes of file data per FILE_DATA frame (bounded, see mux)
    chunk_rate_bps: float = 400_000.0  # token-bucket cap for image bytes on the shared channel
    chunk_burst_bytes: int = 8192
    tm_rate_hz: float = 2.0
    nak_timeout_s: float = 0.3         # receiver: no progress this long -> NAK (T5 worst-case choice)
    eof_timeout_s: float = 1.0         # sender: no FIN/NAK this long after EOF -> resend EOF
    max_nak_rounds: int = 25
    transfer_timeout_s: float = 120.0  # whole transfer; past this it is reported FAILED (unrecoverable)
    grant_max_s: float = 60.0          # watchdog: longest a grant may be held
    grant_idle_s: float = 5.0          # watchdog: revoke if the holder is silent this long
    request_retry_s: float = 1.0       # payload re-sends CH_REQUEST after this
    max_cmd_pend_s: float = 10.0       # SCA: long waits are chunked so the wait stays interruptible
    time_tag_timeout_s: float = 0.0    # forced commands: still release if late by at most this
    exposure_lead_s: float = 0.0       # OBC: send the capture command this early (payload latency compensation)
    hk_backlog: int = 600              # exclusive mode: HK frames buffered while TM is paused


@dataclass
class Config:
    profile: str = "localhost"
    endpoints: Endpoints = field(default_factory=Endpoints)
    chain: ChainParams = field(default_factory=ChainParams)
    storage_dir: str = "runtime/payload_sd"
    ground_dir: str = "runtime/ground_rx"
    obc_state_dir: str = "runtime/obc_state"
    site: dict[str, Any] = field(default_factory=dict)   # device drivers (config/site.yaml)
    source_path: str = ""

    def replace(self, **chain_overrides: Any) -> Config:
        c = copy.deepcopy(self)
        for k, v in chain_overrides.items():
            if hasattr(c.chain, k):
                setattr(c.chain, k, v)
            elif hasattr(c.endpoints, k):
                setattr(c.endpoints, k, v)
            elif hasattr(c, k):
                setattr(c, k, v)
            else:
                raise KeyError(f"unknown config key {k}")
        return c


def _fill(dc: Any, d: dict[str, Any] | None) -> None:
    names = {f.name: f for f in fields(dc)}
    for k, v in (d or {}).items():
        if k not in names:
            raise KeyError(f"unknown key {k!r} for {type(dc).__name__}")
        cur = getattr(dc, k)
        setattr(dc, k, type(cur)(v) if isinstance(cur, (int, float, str)) and not isinstance(cur, bool) else v)


def load(path: str | Path | None = None, profile: str | None = None, site: str | Path | None = None) -> Config:
    p = Path(path) if path else DEFAULT_CONFIG
    doc: dict[str, Any] = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    prof = profile or doc.get("profile", "localhost")
    profiles = doc.get("profiles", {})
    if prof not in profiles:
        raise KeyError(f"profile {prof!r} not in {p} (have {sorted(profiles)})")
    cfg = Config(profile=prof, source_path=str(p))
    pd = profiles[prof] or {}
    ep: dict[str, Any] = {}
    for role, keys in (("obc", {"host": "obc_host", "tmtc_port": "obc_tmtc_port", "bus_port": "obc_bus_port"}),
                       ("ground", {"host": "ground_host", "downlink_port": "ground_downlink_port",
                                   "web_port": "ground_web_port"})):
        for k, v in (pd.get(role) or {}).items():
            if k not in keys:
                raise KeyError(f"unknown key {role}.{k} in profile {prof}")
            ep[keys[k]] = v
    if "bind_host" in pd:
        ep["bind_host"] = pd["bind_host"]
    _fill(cfg.endpoints, ep)
    _fill(cfg.chain, doc.get("chain"))
    _fill(cfg.chain, pd.get("chain"))
    for k in ("storage_dir", "ground_dir", "obc_state_dir"):
        if k in doc:
            setattr(cfg, k, str(doc[k]))
    site_path = Path(site) if site else p.parent / "site.yaml"
    if site_path.exists():
        cfg.site = yaml.safe_load(site_path.read_text(encoding="utf-8")) or {}
    return cfg
