"""CRC-32 (IEEE 802.3 / ISO-HDLC: poly 0x04C11DB7 reflected = 0xEDB88320, init and xor-out 0xFFFFFFFF).

``crc32`` uses ``zlib.crc32`` (the same variant); ``crc32_reference`` is a table-free bitwise version kept
only so a test can show the two agree (check value of b"123456789" is 0xCBF43926).
"""

from __future__ import annotations

import zlib

CHECK_VALUE = 0xCBF43926


def crc32(data: bytes, value: int = 0) -> int:
    return zlib.crc32(data, value) & 0xFFFFFFFF


def crc32_reference(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF
