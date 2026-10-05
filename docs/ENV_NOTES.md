# Environment notes (PLAN_00 R0), 2026-10-05

- OS: Windows 11 Pro 10.0.26200; shells: PowerShell 5.1 (primary) and Git Bash.
- Python: global `python` 3.12.10 (no repo venv; none needed:
  runtime dependency is PyYAML only). numpy 2.5.2, PyYAML 6.0.3, pytest 9.1.1, ruff 0.16.9, mypy 2.3.1,
  opencv 5.0.0 (optional; webcam backend only), Pillow 12.3.0 (not used).
- `.venv-nasaplan`: not created (no extra dependency was needed). Nothing installed.
- satsim: importable with `PYTHONPATH=..\wsw-satsim\src` (branch nasa-plan-16-satsim); the shared twin answered
  `twin_ctl.py status` (all endpoints incl. payload_link). The repo never edits satsim.
- git 2.55. Network: not needed (offline repo). gcc/octave/pandoc/ffmpeg: not needed.
- Env for every command: `PYTHONUTF8=1`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONPATH=<ROOT>\wsw-satsim\src` (optional).
