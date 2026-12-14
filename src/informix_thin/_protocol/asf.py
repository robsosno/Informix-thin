"""The ASF handshake: one request frame and one response frame before SQLI starts."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..errors import OperationalError, ProtocolError, server_error
from .stream import Proto, Stream

_SL_CONNECT_REQUEST = 1
_SL_ACCEPT = 2
_SL_REJECT = 3
_SL_REDIRECT = 13
_SL_PROTOCOL = 60
_PROTOCOL_LEVEL = 61

_ASSOC = 100
_ASCBINARY = 101
_ASCINITRESP = 102
_ASCDBLIST = 103
_ASCINITREQ = 104
_ASCENV = 106
_ASCPINFO = 107
_ASCBPARMS = 108
_ASCMISC_60 = 116
_ASCEOT = 127

OPTION_SQLHOSTS_GROUP = 0x2000000


@dataclass
class LoginSettings:
    server: str
    user: str
    password: str
    database: str | None
    env: dict[str, str] = field(default_factory=dict)
    host_name: str = ""
    process_id: int = 0
    thread_id: int = 0
    directory: str = ""
    application: str = ""
    sqlhosts_group: bool = False


def _int16(value: int) -> bytes:
    return value.to_bytes(2, "big", signed=True)


def _int32(value: int) -> bytes:
    return value.to_bytes(4, "big", signed=True)


def _counted(text: str, encoding: str) -> bytes:
    """``[length + 1][bytes][NUL]``."""
    data = text.encode(encoding)
    return _int16(len(data) + 1) + data + b"\x00"


def connection_request(settings: LoginSettings, encoding: str) -> bytes:
    def s(text: str) -> bytes:
        return _counted(text, encoding)

    database = _int16(0) if not settings.database else s(settings.database)
    options = 3 | (OPTION_SQLHOSTS_GROUP if settings.sqlhosts_group else 0)
    parts = [
        _int16(_ASSOC),
        _int16(_ASCBINARY),
        _int32(_PROTOCOL_LEVEL),
        s("IEEEM"),
        _int16(_ASCBPARMS),
        b"sqlexec\x00\x00\x00\x00\x00",
        s("9.280"),  # the JDBC version this handshake is taken from
        s("RDS#R000000"),
        s("sqli"),
        _int32(316),
        _int32(0),
        _int32(0),
        _int16(1),
        s(settings.user),
        s(settings.password),
        b"ol\x00\x00\x00\x00\x00\x00",
        _int32(_PROTOCOL_LEVEL),
        b"tlitcp\x00\x00",
        _int32(1),
        _int16(_ASCINITREQ),
        _int16(11),
        _int32(options),
        s(settings.server),
        database,
        _int16(0) * 4,
        _int16(_ASCENV),
        _int16(len(settings.env)),
        *(s(name) + s(value) for name, value in settings.env.items()),
        _int16(_ASCPINFO),
        _int32(0),
        _int32(settings.process_id & 0x7FFFFFFF),
        _int32(settings.thread_id & 0x7FFFFFFF),
        s(settings.host_name),
        _int16(0),
        s(settings.directory),
        _int16(_ASCMISC_60),
        _int16(10 + len(settings.application.encode(encoding)) + 1),
        _int32(0),
        _int32(0),
        s(settings.application),
        _int16(_ASCEOT),
    ]
    body = b"".join(parts)
    header = _int16(len(body) + 6) + bytes((_SL_CONNECT_REQUEST, _SL_PROTOCOL)) + _int16(0)
    return header + body


class _Frame:
    """Synchronous reading of the already received response body."""

    def __init__(self, data: bytes, encoding: str) -> None:
        self.data = data
        self.pos = 0
        self.encoding = encoding

    def take(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.data):
            raise ProtocolError("malformed login response from the server", -408)
        chunk = self.data[self.pos : self.pos + count]
        self.pos += count
        return chunk

    def int16(self) -> int:
        return int.from_bytes(self.take(2), "big", signed=True)

    def counted(self) -> str:
        length = self.int16()
        return self.take(max(length, 0)).rstrip(b"\x00").decode(self.encoding, "replace")

    def char(self) -> str:
        length = self.int16()
        data = self.take(max(length, 0))
        if length & 1:
            self.pos += 1
        return data.rstrip(b"\x00").decode(self.encoding, "replace")


def read_connection_response(stream: Stream) -> Proto[str]:
    """Returns the server's version string from an accept; raises on reject."""
    length = yield from stream.int16()
    if length < 6:
        raise ProtocolError("the server did not answer with an Informix login response", -408)
    frame = _Frame((yield from stream.read(length - 2)), stream.encoding)
    kind = frame.take(1)[0]
    frame.take(3)
    if kind not in (_SL_ACCEPT, _SL_REJECT, _SL_REDIRECT):
        raise ProtocolError("unrecognized login response from the server", -408)
    if frame.int16() != _ASSOC or frame.int16() != _ASCBINARY:
        raise ProtocolError("unrecognized login response from the server", -408)

    frame.take(4)  # protocol level
    frame.take(frame.int16())  # float type
    if frame.int16() != _ASCBPARMS:
        raise ProtocolError("malformed login response: missing connection parameters", -408)
    frame.take(12)  # "sqlexec"
    version = frame.counted()
    frame.counted()  # serial number
    frame.counted()  # application id
    frame.take(12 + 2)  # capability words and the constant 1
    for _ in range(2):  # user and password echoes
        size = frame.int16()
        if size > 0:
            frame.take(size)
    frame.take(24)  # protocol and network block

    svc_error = 0
    detail = ""
    segment = frame.int16()
    if segment == _ASCINITRESP:
        frame.take(6)
        svc_error = frame.int16()
        frame.int16()  # os error
        frame.int16()  # warnings
        for _ in range(frame.int16()):
            if frame.int16() < 0:
                break
            detail = frame.char()
    elif segment == _ASCDBLIST:
        frame.int16()
        detail = frame.char()
    elif segment != _ASCEOT:
        raise ProtocolError(f"malformed login response: unexpected segment {segment}", -408)

    if kind == _SL_REDIRECT:
        raise OperationalError(f"the server redirected the connection to: {detail}", -79998)
    if kind == _SL_REJECT:
        if svc_error:
            error = server_error(svc_error, 0, detail)
            raise OperationalError(error.message, svc_error)
        raise OperationalError("the server rejected the connection", -908)
    return version
