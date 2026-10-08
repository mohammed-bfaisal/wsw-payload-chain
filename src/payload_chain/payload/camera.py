"""Pluggable camera interface. Backends: synthetic, file (JPEG fixtures), OpenCV webcam, Raspberry Pi libcamera,
and the satsim twin / replay (in ``satsim_io``). Hardware libraries are imported lazily, only when that backend
is chosen, and are never needed by the tests.

Every image says where it came from (``source``: SIMULATED | FIXTURE | TWIN | REPLAY | REAL).
"""

from __future__ import annotations

import glob
import random
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class CapturedImage:
    data: bytes
    ext: str                               # "jpg" | "png"
    source: str
    meta: dict[str, Any] = field(default_factory=dict)


class Camera(Protocol):
    name: str

    def capture(self, t: float) -> CapturedImage: ...


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """Minimal PNG encoder (8-bit RGB, filter 0) with zlib only: deterministic, no imaging library needed."""
    raw = b"".join(b"\x00" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


class SyntheticCamera:
    """Deterministic test card (SIMULATED): gradient + frame counter bars + seeded sensor noise, PNG encoded."""

    name = "synthetic"

    def __init__(self, width: int = 320, height: int = 240, noise: int = 24, seed: int = 7) -> None:
        self.w, self.h, self.noise, self.seed = width, height, noise, seed
        self.n = 0

    def capture(self, t: float) -> CapturedImage:
        self.n += 1
        rng = random.Random(self.seed * 100_003 + self.n)
        noise = rng.randbytes(self.w * self.h)
        px = bytearray(self.w * self.h * 3)
        bar = (self.n * 37) % self.w
        for y in range(self.h):
            for x in range(self.w):
                i = (y * self.w + x) * 3
                nz = noise[y * self.w + x] % (self.noise + 1) if self.noise else 0
                on_bar = abs(x - bar) < 6
                px[i] = (x * 255 // self.w + nz) & 0xFF
                px[i + 1] = (y * 255 // self.h + nz) & 0xFF
                px[i + 2] = 255 if on_bar else (int(t * 10) + nz) & 0xFF
        return CapturedImage(encode_png(self.w, self.h, bytes(px)), "png", "SIMULATED",
                             {"frame": self.n, "width": self.w, "height": self.h, "backend": self.name})


class FileCamera:
    """Cycles through image files (JPEG fixtures) - labelled FIXTURE."""

    name = "file"

    def __init__(self, pattern: str | Path) -> None:
        self.files = sorted(glob.glob(str(pattern)))
        if not self.files:
            raise FileNotFoundError(f"no image files match {pattern}")
        self.n = 0

    def capture(self, t: float) -> CapturedImage:
        p = Path(self.files[self.n % len(self.files)])
        self.n += 1
        ext = p.suffix.lower().lstrip(".").replace("jpeg", "jpg")
        return CapturedImage(p.read_bytes(), ext, "FIXTURE", {"file": p.name, "backend": self.name})


class OpenCvCamera:
    """USB webcam through OpenCV (REAL). ``cv2`` is imported on first use only."""

    name = "opencv"

    def __init__(self, index: int = 0, quality: int = 85) -> None:
        self.index, self.quality = index, quality
        self.cap: Any = None

    def capture(self, t: float) -> CapturedImage:
        import cv2

        if self.cap is None:
            self.cap = cv2.VideoCapture(self.index)
        ok, img = self.cap.read()
        if not ok:
            raise RuntimeError(f"webcam {self.index}: no frame")
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        return CapturedImage(jpg.tobytes(), "jpg", "REAL",
                             {"width": int(img.shape[1]), "height": int(img.shape[0]), "backend": self.name})


class LibcameraCamera:
    """Raspberry Pi camera via picamera2/libcamera (REAL). Imported on first use only."""

    name = "libcamera"

    def __init__(self, size: tuple[int, int] = (1280, 960)) -> None:
        self.size = size
        self.cam: Any = None

    def capture(self, t: float) -> CapturedImage:
        import io

        from picamera2 import Picamera2

        if self.cam is None:
            self.cam = Picamera2()
            self.cam.configure(self.cam.create_still_configuration(main={"size": self.size}))
            self.cam.start()
        buf = io.BytesIO()
        self.cam.capture_file(buf, format="jpeg")
        return CapturedImage(buf.getvalue(), "jpg", "REAL", {"width": self.size[0], "height": self.size[1],
                                                             "backend": self.name})


class SerialEsp32Camera:
    """ESP32-CAM on a serial port running ``firmware/esp32cam_serial`` (REAL). pyserial imported on first use.

    Protocol: send ``SNAP``; reply ``IMG <n> <ms>`` line, n JPEG bytes, ``END``."""

    name = "esp32cam_serial"

    def __init__(self, port: str, baud: int = 921600, timeout_s: float = 5.0, serial_obj: Any = None) -> None:
        self.port, self.baud, self.timeout_s = port, baud, timeout_s
        self._ser = serial_obj
        self.n = 0

    def _open(self) -> Any:
        if self._ser is None:
            import time

            import serial

            self._ser = serial.Serial(self.port, self.baud, timeout=self.timeout_s)
            time.sleep(2.0)                    # port open resets the board; wait for the camera to come up
            self._ser.reset_input_buffer()
        return self._ser

    def capture(self, t: float) -> CapturedImage:
        ser = self._open()
        ser.reset_input_buffer()
        ser.write(b"SNAP\n")
        ser.flush()
        for _ in range(50):                    # skip boot / comment lines until the IMG header
            line = ser.readline().decode("utf-8", "ignore").strip()
            if line.startswith("IMG "):
                break
            if line.startswith("ERR"):
                raise RuntimeError(f"ESP32-CAM on {self.port}: {line}")
        else:
            raise RuntimeError(f"ESP32-CAM on {self.port}: no IMG header (flash esp32cam_serial, check port/baud)")
        parts = line.split()
        n, ms = int(parts[1]), float(parts[2]) if len(parts) > 2 else 0.0
        data = ser.read(n)
        if len(data) != n:
            raise RuntimeError(f"ESP32-CAM: short image {len(data)}/{n} bytes")
        if data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
            raise RuntimeError("ESP32-CAM: data is not a complete JPEG")
        self.n += 1
        return CapturedImage(data, "jpg", "REAL", {"backend": self.name, "port": self.port, "bytes": n,
                                                   "device_capture_ms": ms, "frame": self.n})


def make_camera(site: dict[str, Any], repo_root: Path | None = None) -> Camera:
    """Build the camera named in ``config/site.yaml`` (``camera.driver``)."""
    cfg = dict(site.get("camera", {}) or {})
    drv = str(cfg.get("driver", "synthetic"))
    root = repo_root or Path.cwd()
    if drv == "synthetic":
        return SyntheticCamera()
    if drv == "file":
        return FileCamera(root / str(cfg.get("file_glob", "fixtures/images/*.jpg")))
    if drv == "opencv":
        return OpenCvCamera(int(cfg.get("opencv_index", 0)))
    if drv == "libcamera":
        return LibcameraCamera()
    if drv == "esp32cam_serial":
        return SerialEsp32Camera(str(cfg.get("serial_port", "COM3")), int(cfg.get("baud", 921600)))
    if drv in ("twin", "replay"):
        from ..satsim_io import sources

        cam: Camera = sources.make_camera(drv, cfg, root)
        return cam
    raise ValueError(f"unknown camera driver {drv!r}")
