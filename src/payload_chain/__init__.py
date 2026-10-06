"""wsw-payload-chain: WSW 2026 Experiment 3 (establishing the payload chain).

Three processes - ``ground``, ``obc`` and ``payload`` - plus ``common`` (framing, CRC, config, clock, logging,
priority mux, CFDP-inspired chunked file transfer). Each role's logic is a transport-free *core* driven by
``handle(frame, now)`` and ``poll(now)``; the socket runtime (``runtime.py``) and the deterministic in-process
harness (``harness.py``) drive the same cores.
"""

__version__ = "0.1.0"
