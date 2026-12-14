"""Large objects: BYTE/TEXT through SQ_FETCHBLOB, CLOB/BLOB through server routines
(FastPath) and SQ_LODATA."""

from __future__ import annotations

from .._codec.bind import BindValue, encode_value, opaque, write_bind
from ..errors import ProtocolError
from . import messages as m
from .describe import Statement
from .session import Session
from .stream import Proto

_LO_READ = 0
_LO_WRITE = 2
_BUFFER = 32000
_LO_RDONLY = 4
_LO_RDWR = 8
_LOCATOR_SIZE = 72
_STAT_SIZE = 644
_SPEC_SIZE = 596

# The server resolves these by their text, stray spaces included.
_CREATE = "function informix.ifx_lo_create( ifx_lo_spec,integer,blob)"
_OPEN = "function informix.ifx_lo_open(blob ,integer)"
_CLOSE = "function informix.ifx_lo_close(integer)"
_SEEK = "function informix.ifx_lo_seek(integer,int8,integer,int8)"
_STAT = "function informix.ifx_lo_stat(int, ifx_lo_stat)"


def fetch_blob(session: Session, statement: Statement, descriptor: bytes) -> Proto[bytes]:
    """The value of a BYTE or TEXT column, given its descriptor from the row."""
    w = session.writer()
    w.int16(m.ID)
    w.int16(statement.id)
    w.int16(m.FETCHBLOB)
    w.padded(descriptor)
    reply = yield from session.exchange(w)
    return b"".join(reply.blob)


class Routines:
    """Server routines called directly; their handles are cached per connection."""

    def __init__(self) -> None:
        self.handles: dict[str, tuple[str, int]] = {}

    def call(self, session: Session, signature: str, args: list[BindValue]) -> Proto[list]:
        routine = self.handles.get(signature)
        if routine is None:
            data = signature.encode(session.encoding)
            w = session.writer()
            w.int16(m.GETROUTINE)
            w.byte(0)  # by name
            w.int32(len(data)) if session.caps.long_text else w.int16(len(data))
            w.padded(data)
            w.int16(0)
            reply = yield from session.exchange(w)
            if reply.routine is None:
                raise ProtocolError("the server did not return a routine handle", -408)
            routine = self.handles[signature] = reply.routine
        database, handle = routine
        w = session.writer()
        w.int16(m.EXFPROUTINE)
        w.char(database)
        w.int32(handle)
        w.int16(len(args))
        w.int16(0)
        if args:
            write_bind(w, args)
        reply = yield from session.exchange(w)
        if reply.values is None:
            raise ProtocolError("the routine call returned no values", -408)
        return reply.values

    # ------------------------------------------------------------ smart large objects

    def _lo_header(self, session: Session, operation: int, fd: int, size: int):
        w = session.writer()
        w.int16(m.LODATA)
        w.int16(operation)
        w.int16(fd)
        w.int32(size)
        w.int16(_BUFFER)
        return w

    def read(self, session: Session, locator: bytes) -> Proto[bytes]:
        enc = session.encoding
        handle = opaque("blob", locator, 0)
        fd = (yield from self.call(session, _OPEN, [handle, encode_value(_LO_RDONLY, enc)]))[0]
        fd_bind = encode_value(fd, enc)
        try:
            stat = (
                yield from self.call(session, _STAT, [fd_bind, opaque("ifx_lo_stat", bytes(_STAT_SIZE), 0)])
            )[0]
            # A "long" inside an opaque value: low word, high word, sign.
            sign = int.from_bytes(stat[12:14], "big", signed=True)
            size = int.from_bytes(stat[4:8], "big") | (int.from_bytes(stat[8:12], "big") << 32)
            if sign <= 0 or size == 0:
                return b""
            zero = BindValue(17, b"\x00\x01" + bytes(8), 10)  # INT8 0
            yield from self.call(session, _SEEK, [fd_bind, zero, encode_value(0, enc), zero])
            reply = yield from session.exchange(self._lo_header(session, _LO_READ, fd, size))
            return b"".join(reply.lo_data)[:size]
        finally:
            if not session.in_flight:
                yield from self.call(session, _CLOSE, [fd_bind])

    def create(self, session: Session, data: bytes) -> Proto[bytes]:
        """Store ``data`` as a new smart large object and return its locator."""
        enc = session.encoding
        created = yield from self.call(
            session,
            _CREATE,
            [
                opaque("ifx_lo_spec", _default_spec(), 0),
                encode_value(_LO_RDWR, enc),
                opaque("blob", bytes(_LOCATOR_SIZE), 0),
            ],
        )
        locator, fd = created[0], created[1]
        if not isinstance(locator, bytes):
            raise ProtocolError("ifx_lo_create did not return a locator", -408)
        try:
            # The server never answers a write of zero bytes, so it is not sent.
            if data:
                w = self._lo_header(session, _LO_WRITE, fd, len(data))
                for start in range(0, len(data), _BUFFER):
                    chunk = data[start : start + _BUFFER]
                    w.int16(len(chunk))
                    w.padded(chunk)
                yield from session.exchange(w)
        finally:
            if not session.in_flight:
                yield from self.call(session, _CLOSE, [encode_value(fd, enc)])
        return locator


def _default_spec() -> bytes:
    spec = bytearray(_SPEC_SIZE)
    spec[0:4] = b"\xda\xda\xfe\xed"  # magic number
    minus_one = b"\x00\x00\x00\x01\x00\x00\x00\x00\xff\xff"  # the "long" -1
    spec[12:22] = minus_one  # estimated size
    spec[24:34] = minus_one  # size limit
    spec[36:40] = b"\xff\xff\xff\xff"  # extent size
    spec[572:580] = b"\xff" * 8
    return bytes(spec)


def locator_value(locator: bytes, clob: bool) -> BindValue:
    return opaque("clob" if clob else "blob", locator, len(locator), "informix")


def null_locator(clob: bool) -> BindValue:
    return BindValue(44, None, owner="informix", name="clob" if clob else "blob")
