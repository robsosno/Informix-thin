"""Big-endian wire primitives: pure functions on bytes."""

from __future__ import annotations

import struct

_INT16 = struct.Struct(">h")
_INT32 = struct.Struct(">i")
_INT64 = struct.Struct(">q")
_REAL = struct.Struct(">f")
_DOUBLE = struct.Struct(">d")
_INT8 = struct.Struct(">hII")

pack_int16 = _INT16.pack
pack_int32 = _INT32.pack
pack_int64 = _INT64.pack
pack_real = _REAL.pack
pack_double = _DOUBLE.pack

INT8_SIZE = 10


def pack_int8(value: int) -> bytes:
    """INT8: sign word, then the magnitude as two 32-bit halves, low half first."""
    sign = 1
    if value < 0:
        sign = -1
        value = -value
    return _INT8.pack(sign, value & 0xFFFFFFFF, value >> 32)


def unpack_int8(data: bytes, pos: int = 0) -> int | None:
    sign, low, high = _INT8.unpack_from(data, pos)
    if sign == 0:
        return None
    value = (high << 32) | low
    return -value if sign < 0 else value


class Writer:
    """Builds one request in memory, so nothing is sent until all of it could be encoded."""

    __slots__ = ("buf", "encoding")

    def __init__(self, encoding: str) -> None:
        self.buf = bytearray()
        self.encoding = encoding

    def __len__(self) -> int:
        return len(self.buf)

    def byte(self, value: int) -> None:
        self.buf.append(value)

    def int16(self, value: int) -> None:
        self.buf += _INT16.pack(value)

    def int32(self, value: int) -> None:
        self.buf += _INT32.pack(value)

    def raw(self, data: bytes) -> None:
        self.buf += data

    def padded(self, data: bytes) -> None:
        self.buf += data
        if len(data) & 1:
            self.buf.append(0)

    def char(self, text: str) -> None:
        """A counted string: 2-byte length, bytes, pad to even."""
        data = text.encode(self.encoding)
        self.int16(len(data))
        self.padded(data)
