"""ESP32-CAM serial camera and MPU9250 ADCS drivers against fake serial ports (no hardware needed)."""

from __future__ import annotations

import math
import time

import pytest

from payload_chain.obc import mpu9250
from payload_chain.obc.adcs_source import make_adcs
from payload_chain.payload.camera import SerialEsp32Camera, make_camera

JPG = b"\xff\xd8" + b"\x01\x02\x03" * 100 + b"\xff\xd9"


class FakeCamPort:
    def __init__(self, reply: bytes) -> None:
        self.buf, self.sent, self.reply = b"", [], reply

    def reset_input_buffer(self) -> None:
        self.buf = b""

    def write(self, b: bytes) -> int:
        self.sent.append(b)
        if b.strip() == b"SNAP":
            self.buf = self.reply
        return len(b)

    def flush(self) -> None: ...

    def readline(self) -> bytes:
        i = self.buf.find(b"\n")
        if i < 0:
            out, self.buf = self.buf, b""
            return out
        out, self.buf = self.buf[:i + 1], self.buf[i + 1:]
        return out

    def read(self, n: int) -> bytes:
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


def test_esp32cam_capture_ok() -> None:
    port = FakeCamPort(b"# boot\nIMG %d 37\n" % len(JPG) + JPG + b"\nEND\n")
    img = SerialEsp32Camera("FAKE", serial_obj=port).capture(0.0)
    assert img.data == JPG and img.ext == "jpg" and img.source == "REAL"
    assert img.meta["device_capture_ms"] == 37.0 and port.sent == [b"SNAP\n"]


def test_esp32cam_rejects_truncated_and_non_jpeg() -> None:
    with pytest.raises(RuntimeError, match="short image"):
        SerialEsp32Camera("FAKE", serial_obj=FakeCamPort(b"IMG 500 5\n" + JPG[:50])).capture(0.0)
    bad = b"\x00" * 20
    with pytest.raises(RuntimeError, match="not a complete JPEG"):
        SerialEsp32Camera("FAKE", serial_obj=FakeCamPort(b"IMG 20 5\n" + bad)).capture(0.0)
    with pytest.raises(RuntimeError, match="ERR nocam"):
        SerialEsp32Camera("FAKE", serial_obj=FakeCamPort(b"ERR nocam\n")).capture(0.0)


def test_make_camera_driver_name() -> None:
    assert make_camera({"camera": {"driver": "esp32cam_serial", "serial_port": "COM9"}}).name == "esp32cam_serial"


def _filter_run(a: tuple[float, float, float], m: tuple[float, float, float], seconds: float = 3.0) -> list[float]:
    f = mpu9250.Madgwick()
    for _ in range(int(seconds * 100)):
        f.update(a, (0.0, 0.0, 0.0), m, 0.01)
    return f.q


def test_madgwick_level_is_identity_and_unit() -> None:
    q = _filter_run((0.0, 0.0, 9.81), (20.0, 0.0, 40.0))
    assert math.isclose(sum(c * c for c in q), 1.0, abs_tol=1e-9)
    assert abs(q[0]) > 0.999


def test_madgwick_tilt_converges_to_gravity() -> None:
    ang = math.radians(30)                      # roll 30 deg: gravity appears on +y and +z in the sensor frame
    q = _filter_run((0.0, 9.81 * math.sin(ang), 9.81 * math.cos(ang)), (20.0, 0.0, 40.0), 5.0)
    roll = math.degrees(math.atan2(2 * (q[0] * q[1] + q[2] * q[3]), 1 - 2 * (q[1] ** 2 + q[2] ** 2)))
    assert abs(roll - 30.0) < 2.0


def test_madgwick_integrates_gyro() -> None:
    f = mpu9250.Madgwick(beta=0.0)
    for _ in range(100):                        # 90 deg/s about z for 1 s, no correction
        f.update((0.0, 0.0, 9.81), (0.0, 0.0, 90.0), (0.0, 0.0, 0.0), 0.01)
    w, _x, _y, z = f.q
    assert abs(math.degrees(2 * math.atan2(z, w)) - 90.0) < 2.0


class FakeImuPort:
    def __init__(self) -> None:
        self.lines = ["# esp32_mpu9250 ready mag=ok", "t,ax,ay,az,gx,gy,gz,mx,my,mz"]
        self.lines += [f"{i * 0.01:.4f},0.0,0.0,9.81,0.0,0.0,0.0,20.0,0.0,40.0" for i in range(30)] + ["junk"]
        self.sent: list[str] = []

    def write(self, b: bytes) -> int:
        self.sent.append(b.decode().strip())
        return len(b)

    def flush(self) -> None: ...

    def reset_input_buffer(self) -> None: ...

    def readline(self) -> bytes:
        if self.lines:
            return (self.lines.pop(0) + "\n").encode()
        time.sleep(0.01)
        return b""

    def close(self) -> None: ...


def test_mpu9250_live_with_fake_port() -> None:
    port = FakeImuPort()
    d = mpu9250.Mpu9250Adcs("FAKE", serial_obj=port)
    d.start()
    t_end = time.time() + 3
    while d.n_rows < 30 and time.time() < t_end:
        time.sleep(0.01)
    rec = d.sample(5.0)
    d.close()
    assert rec.source == "REAL" and abs(sum(c * c for c in rec.q) - 1) < 1e-9 and d.n_bad == 1
    assert port.sent[:3] == ["STOP", "RATE 100", "START"]


def test_mpu9250_no_data_raises() -> None:
    p = FakeImuPort()
    p.lines = []
    d = mpu9250.Mpu9250Adcs("FAKE", serial_obj=p)
    with pytest.raises(RuntimeError, match="no samples"):
        d.sample(0.0)
    d.close()


def test_make_adcs_driver_name() -> None:
    for d in ("mpu6050", "mpu9250"):
        assert type(make_adcs({"adcs": {"driver": d, "serial_port": "COM9"}})).__name__ == "Mpu9250Adcs"
