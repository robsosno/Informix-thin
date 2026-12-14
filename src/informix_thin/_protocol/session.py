"""One SQLI session: login, the request/reply exchange and the reply messages.

Nothing here touches a socket; every operation that talks to the server is a generator,
see :mod:`informix_thin._protocol.stream`.
"""

from __future__ import annotations

from collections.abc import Callable

from .._codec import rows as codec_rows
from .._codec.wire import Writer
from ..errors import (
    Error,
    NotSupportedError,
    OperationalError,
    ProtocolError,
    server_error,
)
from . import messages as m
from .asf import LoginSettings, connection_request, read_connection_response
from .capabilities import CLIENT_PROTOCOLS, CLIENT_PROTOCOLS_EXTENDED, Capabilities
from .describe import Statement, read_describe
from .stream import Proto, Stream

#: A PAM handler answers one challenge: (prompt text, style) -> answer.
PamHandler = Callable[[str, int], str]

PAM_PROMPT_ECHO_OFF = 1
PAM_PROMPT_ECHO_ON = 2
PAM_ERROR_MSG = 3
PAM_TEXT_INFO = 4

_MI_DIAGNOSTIC = -937
_OUT_PARAMETERS = -9752


class Reply:
    """Everything one reply carried."""

    __slots__ = (
        "error",
        "rows",
        "row_errors",
        "statement",
        "plan_of",
        "done",
        "rows_affected",
        "serial",
        "serial8",
        "bigserial",
        "closed",
        "blob",
        "lo_data",
        "lo_written",
        "routine",
        "values",
        "notices",
    )

    def __init__(self, plan_of: Statement | None = None) -> None:
        self.error: Error | None = None
        self.rows: list = []
        self.row_errors: list = []
        self.statement: Statement | None = None
        self.plan_of = plan_of
        self.done: list[int] = []  # one row count per SQ_DONE
        self.rows_affected = 0
        self.serial = 0
        self.serial8 = 0
        self.bigserial = 0
        self.closed = False  # the server closed the cursor after the last row
        self.blob: list[bytes] = []
        self.lo_data: list[bytes] = []
        self.lo_written = 0
        self.routine: tuple[str, int] | None = None
        self.values: list | None = None
        self.notices: list[str] = []


class Session:
    def __init__(self, encoding: str = "iso8859-1", trim_char: bool = False) -> None:
        self.stream = Stream(encoding)
        self.encoding = encoding
        self.trim_char = trim_char
        self.caps = Capabilities()
        self.server_version = ""
        self.in_transaction = False
        self.in_flight = False  #: a request is out and its reply has not been read to the end

    def writer(self) -> Writer:
        return Writer(self.encoding)

    # ------------------------------------------------------------------ login

    def login(
        self,
        settings: LoginSettings,
        pam: PamHandler | None = None,
        large_row_formats: bool = True,
    ) -> Proto[None]:
        """ASF handshake, then SQ_PROTOCOLS, PAM if asked for, and SQ_VERSION - in this
        order; remote servers drop the connection when SQ_VERSION comes first."""
        self.in_flight = True
        try:
            request = connection_request(settings, self.encoding)
        except UnicodeEncodeError as exc:
            raise OperationalError(
                f"a login value cannot be written in the code set {self.encoding}"
            ) from exc
        yield request
        yield from read_connection_response(self.stream)

        vector = CLIENT_PROTOCOLS_EXTENDED if large_row_formats else CLIENT_PROTOCOLS
        w = self.writer()
        w.int16(m.PROTOCOLS)
        w.int16(len(vector))
        w.padded(vector)
        server_vector = b""
        w.int16(m.EOT)
        yield bytes(w.buf)
        stream = self.stream
        while True:
            code = yield from stream.int16()
            if code == m.EOT:
                break
            if code == m.PROTOCOLS:
                size = yield from stream.int16()
                server_vector = yield from stream.padded(size)
            elif code == m.ERR:
                reply = Reply()
                yield from self._read_error(reply)
                if reply.error:
                    yield from self._expect(m.EOT)
                    raise reply.error
            else:
                raise ProtocolError(f"unexpected message {code} during login", -408)

        if pam is not None:
            yield from self._authenticate_pam(pam)

        w = self.writer()
        w.int16(m.VERSION)
        reply = yield from self.exchange(w)
        del reply
        self.caps = Capabilities.negotiate(self.server_version, server_vector, large_row_formats)

    def _authenticate_pam(self, handler: PamHandler) -> Proto[None]:
        stream = self.stream
        w = self.writer()
        w.int16(m.ACK)
        w.int16(m.EOT)
        yield bytes(w.buf)
        while True:
            code = yield from stream.int16()
            if code == m.ACCEPT:
                yield from self._expect(m.EOT)
                return
            if code == m.CHALLENGE:
                style = yield from stream.int16()
                length = yield from stream.int16()
                prompt = (yield from stream.padded(length)).decode(self.encoding, "replace")
                yield from self._expect(m.EOT)
                if style in (PAM_ERROR_MSG, PAM_TEXT_INFO):
                    continue
                answer = handler(prompt, style).encode(self.encoding)
                if len(answer) > 512:
                    raise OperationalError("a PAM answer is limited to 512 bytes", -79886)
                w = self.writer()
                w.int16(m.RESPONSE)
                w.int16(len(answer))
                w.padded(answer)
                w.int16(m.EOT)
                yield bytes(w.buf)
                continue
            if code in (m.EXIT, m.EOT, m.ERR):
                raise OperationalError("[SQL -79885] PAM authentication failed", -79885)
            raise ProtocolError(f"unexpected message {code} during PAM authentication", -408)

    def _expect(self, expected: int) -> Proto[None]:
        code = yield from self.stream.int16()
        if code != expected:
            raise ProtocolError(f"expected message {expected}, the server sent {code}", -408)

    # ------------------------------------------------------------------ exchange

    def exchange(self, writer: Writer, reply: Reply | None = None, check: bool = True) -> Proto[Reply]:
        """Send one request and read its whole reply. A server error is raised only after
        the reply has been read, which keeps the connection usable."""
        writer.int16(m.EOT)
        reply = reply or Reply()
        self.in_flight = True
        yield writer.buf
        yield from self._read_reply(reply)
        self.in_flight = False
        if check:
            if reply.error is not None:
                raise reply.error
            if reply.row_errors:
                raise reply.row_errors[0]
        return reply

    def _read_reply(self, reply: Reply) -> Proto[None]:
        stream = self.stream
        caps = self.caps
        while True:
            code = yield from stream.int16()
            if code == m.TUPLE:
                yield from self._read_tuples(reply)
            elif code == m.EOT:
                return
            elif code == m.DONE:
                yield from stream.int16()  # warnings
                rows = yield from (stream.int64() if caps.long_rowid else stream.int32())
                yield from (stream.int64() if caps.long_rowid else stream.int32())  # row id
                reply.serial = yield from stream.int32()
                reply.rows_affected = rows
                reply.done.append(rows)
            elif code == m.COST:
                yield from stream.read(8)
            elif code == m.DESCRIBE:
                reply.statement = yield from read_describe(stream, caps)
            elif code == m.CLOSE:
                reply.closed = True
            elif code == m.ERR:
                yield from self._read_error(reply)
            elif code == m.XACTSTAT:
                yield from stream.int16()  # event
                self.in_transaction = (yield from stream.int16()) != 0
                yield from stream.int16()  # previous state
            elif code == m.INSERTDONE:
                data = yield from stream.read(10)
                sign = int.from_bytes(data[:2], "big", signed=True)
                value = int.from_bytes(data[2:6], "big") | (int.from_bytes(data[6:10], "big") << 32)
                reply.serial8 = sign * value
                if caps.bigint:
                    reply.bigserial = yield from stream.int64()
            elif code == m.BLOB:
                size = (yield from stream.int16()) & 0xFFFF
                if size:
                    reply.blob.append((yield from stream.padded(size)))
            elif code == m.VERSION:
                self.server_version = yield from stream.char()
            elif code == m.PROTOCOLS:
                size = yield from stream.int16()
                yield from stream.padded(size)
            elif code == m.TUPID:
                yield from stream.int32()
            elif code == m.GETROUTINE:
                database = yield from stream.char()
                reply.routine = (database, (yield from stream.int32()))
            elif code == m.FPROUTINE:
                yield from self._read_routine_values(reply)
            elif code == m.LODATA:
                yield from self._read_lo_data(reply)
            elif code == m.PUTERR:
                yield from (stream.int64() if caps.long_rowid else stream.int32())
                yield from self._read_error(reply)
            elif code == m.FILE:
                yield from self._refuse_client_file()
            elif code == m.EXIT:
                return
            else:
                raise ProtocolError(f"the server sent the unknown message {code}", -408)

    def _read_tuples(self, reply: Reply) -> Proto[None]:
        stream = self.stream
        statement = reply.plan_of
        if statement is None:
            raise ProtocolError("the server sent a row that was not asked for", -408)
        caps = self.caps
        stream.pos -= 2  # the decoder starts at the message code
        while True:
            stream.pos = codec_rows.decode_tuples(
                stream.buf,
                stream.pos,
                statement.plan,
                statement.walk,
                self.encoding,
                self.trim_char,
                caps.varchar_varlen,
                caps.extended_descriptor,
                reply.rows,
                reply.row_errors,
            )
            # Is the next message another row that has not arrived completely?
            if stream.available < 2:
                return
            if stream.buf[stream.pos : stream.pos + 2] != b"\x00\x0e":
                return
            head = 8 if caps.extended_descriptor else 6
            yield from stream.need(head)
            size = int.from_bytes(stream.buf[stream.pos + 4 : stream.pos + head], "big", signed=True)
            if size < 0:
                raise ProtocolError("negative row size", -408)
            yield from stream.need(head + size + (size & 1))

    def _read_error(self, reply: Reply) -> Proto[None]:
        stream = self.stream
        sqlcode = yield from stream.int16()
        isamcode = yield from stream.int16()
        offset = yield from (stream.int32() if self.caps.long_text else stream.int16())
        message = "" if sqlcode == -368 else (yield from stream.char()).strip()
        if sqlcode == 100:  # "no rows", a warning
            return
        if sqlcode not in (0, _MI_DIAGNOSTIC):
            if reply.error is None:
                if sqlcode == _OUT_PARAMETERS:
                    reply.error = NotSupportedError(
                        "routines with OUT or INOUT parameters are not supported yet", sqlcode
                    )
                else:
                    reply.error = server_error(sqlcode, isamcode, message, offset)
            return
        # The DataBlade diagnostic form: the string above was the routine name; a 5-byte
        # SQLSTATE and the text follow.
        sqlstate = (yield from stream.padded(5)).decode(self.encoding, "replace").strip()
        text = (yield from stream.char()).strip()
        if message:
            text = f"{text} ({message})"
        if sqlcode == _MI_DIAGNOSTIC:
            if reply.error is None:
                reply.error = server_error(sqlcode, isamcode, text, offset, sqlstate)
        else:
            reply.notices.append(text)

    def _refuse_client_file(self) -> Proto[None]:
        """The statement asks to read or write a file on this machine. Not supported."""
        stream = self.stream
        operation = yield from stream.int16()
        if operation != 0:  # only an open can be refused; anything else cannot follow it
            raise ProtocolError("unexpected client file request", -408)
        length = yield from stream.int16()
        yield from stream.padded(length)
        yield from stream.read(12)
        yield from self._expect(m.EOT)
        w = self.writer()
        w.int16(m.ERR)
        w.int16(13)  # EACCES
        w.int16(0)
        w.int32(0) if self.caps.long_text else w.int16(0)
        w.int16(0)
        w.int16(m.EOT)
        yield bytes(w.buf)

    def _read_routine_values(self, reply: Reply) -> Proto[None]:
        stream = self.stream
        values: list = []
        for _ in range((yield from stream.int16())):
            type_word = yield from stream.int16()
            base = type_word & 0xFF
            if (base >= 18 and base not in (52, 53)) or type_word & 0x800:
                yield from stream.char()
                yield from stream.char()
            indicator = yield from stream.int16()
            yield from stream.int16()  # precision
            if indicator == -1:
                values.append(None)
            elif base == 1:
                values.append((yield from stream.int16()))
            elif base in (2, 6):
                values.append((yield from stream.int32()))
            elif base in (52, 53):
                values.append((yield from stream.int64()))
            elif base in (17, 18):
                data = yield from stream.read(10)
                sign = int.from_bytes(data[:2], "big", signed=True)
                value = int.from_bytes(data[2:6], "big") | (int.from_bytes(data[6:10], "big") << 32)
                values.append(sign * value)
            elif base in (0, 13, 15, 16):
                values.append((yield from stream.char()))
            elif base in (40, 41, 44):
                length = yield from stream.int32()
                values.append((yield from stream.padded(length)) if length > 0 else b"")
            else:
                raise ProtocolError(f"unsupported routine result type {base}", -408)
        reply.values = values

    def _read_lo_data(self, reply: Reply) -> Proto[None]:
        stream = self.stream
        operation = yield from stream.int16()
        size = yield from stream.int32()
        if operation == 2:  # write acknowledgement
            if size < 0:
                if reply.error is None:
                    reply.error = server_error(-9810, size, "smart large object write failed")
            else:
                reply.lo_written = size
            return
        if size < 1:
            yield from stream.int16()
            return
        remaining = size
        while remaining > 0:
            chunk = yield from stream.int16()
            if chunk < 0:
                return
            reply.lo_data.append((yield from stream.padded(chunk)))
            remaining -= chunk
            if chunk == 0:
                return
