"""Reading from the reply stream without knowing where the bytes come from.

The protocol code is written as generators. When the buffer does not hold enough bytes a
generator yields the number that is missing (an ``int``) and is resumed with a chunk of
received data; to send a request it yields the bytes. The transport drives it, and the same
code serves blocking sockets, asyncio and tests with a plain buffer.
"""

from __future__ import annotations

import struct
from collections.abc import Generator
from typing import Any, TypeVar

from ..errors import ProtocolError

T = TypeVar("T")

#: What a protocol generator yields (bytes to send, or a count of bytes it needs) and is
#: sent back (received data, or None after sending).
Proto = Generator[Any, Any, T]

_SHORT = struct.Struct(">h")
_INT = struct.Struct(">i")
_LONG = struct.Struct(">q")

_COMPACT_AT = 1 << 16


class Stream:
    __slots__ = ("buf", "pos", "encoding")

    def __init__(self, encoding: str) -> None:
        self.buf = bytearray()
        self.pos = 0
        self.encoding = encoding

    @property
    def available(self) -> int:
        return len(self.buf) - self.pos

    def need(self, count: int) -> Proto[None]:
        """Make at least ``count`` unread bytes available."""
        missing = count - (len(self.buf) - self.pos)
        if missing <= 0:
            return
        if self.pos >= _COMPACT_AT or self.pos == len(self.buf):
            del self.buf[: self.pos]
            self.pos = 0
        while missing > 0:
            data = yield missing
            self.buf += data
            missing -= len(data)

    def read(self, count: int) -> Proto[bytes]:
        if count < 0:
            raise ProtocolError("negative length in a server message", -408)
        if len(self.buf) - self.pos < count:
            yield from self.need(count)
        start = self.pos
        self.pos = start + count
        return bytes(self.buf[start : start + count])

    def padded(self, count: int) -> Proto[bytes]:
        data = yield from self.read(count + (count & 1))
        return data[:count]

    def byte(self) -> Proto[int]:
        if len(self.buf) - self.pos < 1:
            yield from self.need(1)
        value = self.buf[self.pos]
        self.pos += 1
        return value

    def int16(self) -> Proto[int]:
        if len(self.buf) - self.pos < 2:
            yield from self.need(2)
        value = _SHORT.unpack_from(self.buf, self.pos)[0]
        self.pos += 2
        return value

    def int32(self) -> Proto[int]:
        if len(self.buf) - self.pos < 4:
            yield from self.need(4)
        value = _INT.unpack_from(self.buf, self.pos)[0]
        self.pos += 4
        return value

    def int64(self) -> Proto[int]:
        if len(self.buf) - self.pos < 8:
            yield from self.need(8)
        value = _LONG.unpack_from(self.buf, self.pos)[0]
        self.pos += 8
        return value

    def char(self) -> Proto[str]:
        """A counted string, padded to an even length."""
        length = yield from self.int16()
        data = yield from self.padded(length)
        return data.rstrip(b"\x00").decode(self.encoding, "replace")
