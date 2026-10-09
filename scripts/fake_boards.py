"""Two simulated boards on pseudo-terminals, speaking the same serial protocol as the firmware (Linux/macOS only).

    python scripts/fake_boards.py        # prints two device paths; give them to hw_run.py as --cam / --imu

SIMULATED: the JPEG is a generated picture and the IMU a slow synthetic tilt. This tests the software path (drivers,
framing, chain), not the real ESP32-CAM / MPU6050."""

from __future__ import annotations

import math
import os
import sys
import threading
import time


def _jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0" + os.urandom(6000) + b"\xff\xd9"       # JPEG start/end markers + payload


def _readline(fd: int) -> str:
    buf = b""
    while not buf.endswith(b"\n"):
        c = os.read(fd, 1)
        if not c:
            time.sleep(0.01)
            continue
        buf += c
    return buf.decode().strip()


def cam_board(fd: int) -> None:
    n = 0
    while True:
        cmd = _readline(fd)
        if cmd == "PING":
            os.write(fd, b"PONG esp32cam\n")
        elif cmd == "SNAP":
            n += 1
            img = _jpeg()
            os.write(fd, b"IMG %d 42\n" % len(img) + img + b"\nEND\n")


def imu_board(fd: int) -> None:
    streaming, rate, t0 = False, 100, 0.0
    os.set_blocking(fd, False)
    nxt = 0.0
    while True:
        try:
            line = _readline_nb(fd)
        except BlockingIOError:
            line = ""
        if line == "START":
            os.write(fd, b"t,ax,ay,az,gx,gy,gz,mx,my,mz\n")
            streaming, t0, nxt = True, time.monotonic(), 0.0
        elif line == "STOP":
            streaming = False
        elif line.startswith("RATE "):
            rate = int(line.split()[1])
        if streaming:
            t = time.monotonic() - t0
            if t >= nxt:
                nxt += 1.0 / rate
                a = math.radians(25 * math.sin(0.8 * t))                    # slow roll rocking +-25 deg
                w = 25 * 0.8 * math.cos(0.8 * t)
                row = f"{t:.4f},0.0000,{9.81 * math.sin(a):.4f},{9.81 * math.cos(a):.4f},{w:.3f},0.000,0.000,0,0,0\n"
                try:
                    os.write(fd, row.encode())
                except BlockingIOError:
                    pass
        time.sleep(0.002)


_buf = b""


def _readline_nb(fd: int) -> str:
    global _buf
    try:
        _buf += os.read(fd, 256)
    except BlockingIOError:
        pass
    if b"\n" in _buf:
        line, _buf = _buf.split(b"\n", 1)
        return line.decode().strip()
    return ""


def main() -> int:
    if sys.platform == "win32":
        print("pseudo-terminals need Linux/macOS")
        return 1
    pairs = []
    for fn in (cam_board, imu_board):
        m, s = os.openpty()
        import tty

        tty.setraw(m)
        tty.setraw(s)
        pairs.append((fn, m, os.ttyname(s), s))
    for fn, m, _name, _s in pairs:
        threading.Thread(target=fn, args=(m,), daemon=True).start()
    print(f"CAM={pairs[0][2]}\nIMU={pairs[1][2]}", flush=True)
    while True:
        time.sleep(1)


if __name__ == "__main__":
    sys.exit(main())
