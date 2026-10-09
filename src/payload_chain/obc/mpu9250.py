"""MPU6050 / MPU9250 ADCS source (ESP32 + IMU running ``firmware/esp32_mpu6050``).

With an MPU6050 (our kit) there is no magnetometer: mx,my,mz arrive as 0 and the filter runs accel+gyro only, so roll and
pitch are bounded by gravity but yaw is integrated from the gyro and drifts. The chip has no sensor fusion, so the quaternion is estimated here with a Madgwick MARG filter (accel + gyro +
mag). The result is an attitude estimate of a hobby IMU, labelled REAL (the data) but not a calibrated ADCS; the
yaw is only as good as the magnetometer calibration. Body rates are the bias-corrected gyro in deg/s.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any

from .adcs_source import AdcsRecord

BAUD = 921600
_NEED = ("t", "ax", "ay", "az", "gx", "gy", "gz", "mx", "my", "mz")


class Madgwick:
    """Madgwick MARG filter, scalar-first quaternion, sensor frame -> earth frame (NED-like)."""

    def __init__(self, beta: float = 0.1) -> None:
        self.beta = beta
        self.q = [1.0, 0.0, 0.0, 0.0]
        self.ready = False

    def _init_from(self, a: tuple[float, float, float], m: tuple[float, float, float]) -> None:
        ax, ay, az = a
        roll = math.atan2(ay, az)
        pitch = math.atan2(-ax, math.hypot(ay, az))
        mxh = m[0] * math.cos(pitch) + m[2] * math.sin(pitch)
        myh = (m[0] * math.sin(roll) * math.sin(pitch) + m[1] * math.cos(roll) - m[2] * math.sin(roll) * math.cos(pitch))
        yaw = math.atan2(-myh, mxh) if (m[0] or m[1] or m[2]) else 0.0
        cr, sr, cp, sp, cy, sy = (math.cos(roll / 2), math.sin(roll / 2), math.cos(pitch / 2), math.sin(pitch / 2),
                                  math.cos(yaw / 2), math.sin(yaw / 2))
        self.q = [cr * cp * cy + sr * sp * sy, sr * cp * cy - cr * sp * sy,
                  cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy]
        self.ready = True

    def update(self, a: tuple[float, float, float], g_dps: tuple[float, float, float],
               m: tuple[float, float, float], dt: float) -> None:
        if not self.ready:
            self._init_from(a, m)
            return
        q0, q1, q2, q3 = self.q
        gx, gy, gz = (math.radians(v) for v in g_dps)
        qd = [0.5 * (-q1 * gx - q2 * gy - q3 * gz), 0.5 * (q0 * gx + q2 * gz - q3 * gy),
              0.5 * (q0 * gy - q1 * gz + q3 * gx), 0.5 * (q0 * gz + q1 * gy - q2 * gx)]
        an = math.sqrt(sum(v * v for v in a))
        if an > 1e-6:
            ax, ay, az = (v / an for v in a)
            mn = math.sqrt(sum(v * v for v in m))
            if mn > 1e-6:
                mx, my, mz = (v / mn for v in m)
                hx = 2 * mx * (0.5 - q2 * q2 - q3 * q3) + 2 * my * (q1 * q2 - q0 * q3) + 2 * mz * (q1 * q3 + q0 * q2)
                hy = 2 * mx * (q1 * q2 + q0 * q3) + 2 * my * (0.5 - q1 * q1 - q3 * q3) + 2 * mz * (q2 * q3 - q0 * q1)
                bx, bz = math.hypot(hx, hy), (2 * mx * (q1 * q3 - q0 * q2) + 2 * my * (q2 * q3 + q0 * q1)
                                              + 2 * mz * (0.5 - q1 * q1 - q2 * q2))
                f = [2 * (q1 * q3 - q0 * q2) - ax, 2 * (q0 * q1 + q2 * q3) - ay, 2 * (0.5 - q1 * q1 - q2 * q2) - az,
                     2 * bx * (0.5 - q2 * q2 - q3 * q3) + 2 * bz * (q1 * q3 - q0 * q2) - mx,
                     2 * bx * (q1 * q2 - q0 * q3) + 2 * bz * (q0 * q1 + q2 * q3) - my,
                     2 * bx * (q0 * q2 + q1 * q3) + 2 * bz * (0.5 - q1 * q1 - q2 * q2) - mz]
                J = [[-2 * q2, 2 * q3, -2 * q0, 2 * q1],
                     [2 * q1, 2 * q0, 2 * q3, 2 * q2],
                     [0, -4 * q1, -4 * q2, 0],
                     [-2 * bz * q2, 2 * bz * q3, -4 * bx * q2 - 2 * bz * q0, -4 * bx * q3 + 2 * bz * q1],
                     [-2 * bx * q3 + 2 * bz * q1, 2 * bx * q2 + 2 * bz * q0, 2 * bx * q1 + 2 * bz * q3,
                      -2 * bx * q0 + 2 * bz * q2],
                     [2 * bx * q2, 2 * bx * q3 - 4 * bz * q1, 2 * bx * q0 - 4 * bz * q2, 2 * bx * q1]]
            else:
                f = [2 * (q1 * q3 - q0 * q2) - ax, 2 * (q0 * q1 + q2 * q3) - ay, 2 * (0.5 - q1 * q1 - q2 * q2) - az]
                J = [[-2 * q2, 2 * q3, -2 * q0, 2 * q1], [2 * q1, 2 * q0, 2 * q3, 2 * q2],
                     [0, -4 * q1, -4 * q2, 0]]
            grad = [sum(J[r][c] * f[r] for r in range(len(f))) for c in range(4)]
            gn = math.sqrt(sum(v * v for v in grad))
            if gn > 0:
                qd = [qd[i] - self.beta * grad[i] / gn for i in range(4)]
        q = [self.q[i] + qd[i] * dt for i in range(4)]
        n = math.sqrt(sum(v * v for v in q))
        self.q = [v / n for v in q]


def parse_row(names: list[str], line: str) -> dict[str, float] | None:
    parts = line.split(",")
    if len(parts) != len(names):
        return None
    try:
        row = dict(zip(names, (float(p) for p in parts), strict=True))
    except ValueError:
        return None
    return row if all(k in row for k in _NEED) else None


class Mpu9250Adcs:
    """Live ESP32 + MPU9250 over a serial port (``COMx``). A reader thread runs the filter; ``sample`` reads it."""

    def __init__(self, port: str, rate_hz: int = 100, max_age_s: float = 1.0, beta: float = 0.1,
                 serial_obj: Any = None) -> None:
        self.port, self.rate_hz, self.max_age_s = port, rate_hz, max_age_s
        self.filt = Madgwick(beta)
        self._ser = serial_obj
        self._lock = threading.Lock()
        self._last: tuple[float, dict[str, float], list[float]] | None = None
        self._prev_t: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.n_rows = 0
        self.n_bad = 0

    def _cmd(self, text: str) -> None:
        assert self._ser is not None
        self._ser.write((text + "\n").encode())
        self._ser.flush()

    def start(self) -> None:
        if self._ser is None:
            import serial

            self._ser = serial.Serial(self.port, BAUD, timeout=0.5)
            time.sleep(2.5)                    # opening the port resets the ESP32; it also re-calibrates the gyro
            self._ser.reset_input_buffer()
        self._cmd("STOP")
        self._cmd(f"RATE {self.rate_hz}")
        self._cmd("START")
        self._thread = threading.Thread(target=self._run, name="mpu9250-reader", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        names: list[str] | None = None
        assert self._ser is not None
        while not self._stop.is_set():
            try:
                raw = self._ser.readline()
            except (OSError, ValueError):      # port closed or unplugged: the next sample() reports "stream stopped"
                return
            if not raw:
                continue
            line = raw.decode("utf-8", "ignore").strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("t,"):
                names = line.split(",")
                self._prev_t = None
                continue
            row = parse_row(names, line) if names else None
            if row is None:
                self.n_bad += 1
                continue
            dt = 0.0 if self._prev_t is None else min(max(row["t"] - self._prev_t, 0.0), 0.5)
            self._prev_t = row["t"]
            self.filt.update((row["ax"], row["ay"], row["az"]), (row["gx"], row["gy"], row["gz"]),
                             (row["mx"], row["my"], row["mz"]), dt)
            with self._lock:
                self._last = (time.monotonic(), row, list(self.filt.q))
                self.n_rows += 1

    def sample(self, t: float) -> AdcsRecord:
        if self._thread is None:
            self.start()
        with self._lock:
            last = self._last
        if last is None:
            raise RuntimeError(f"IMU on {self.port}: no samples received (flash esp32_mpu9250, check port)")
        age = time.monotonic() - last[0]
        if age > self.max_age_s:
            raise RuntimeError(f"IMU on {self.port}: newest sample is {age:.1f} s old (stream stopped)")
        row = last[1]
        return AdcsRecord(t, last[2], [row["gx"], row["gy"], row["gz"]], "madgwick_marg", "REAL",
                          {"age_s": round(age, 4), "dev_t": row["t"], "accel_ms2": [row["ax"], row["ay"], row["az"]]})

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self._ser is not None:
            try:
                self._cmd("STOP")
                self._ser.close()
            except Exception:
                pass
