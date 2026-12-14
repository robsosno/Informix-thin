"""Stand-ins for a server: a socket that replays recorded exchanges, and a small TCP server
that performs the login and then does what a test tells it to."""

from __future__ import annotations

import json
import socket
import ssl
import struct
import threading
from pathlib import Path

from informix_thin._protocol.capabilities import Capabilities
from informix_thin._protocol.session import Session
from informix_thin._transport.sync import SocketTransport
from informix_thin.connection import Connection

RECORDED = json.loads((Path(__file__).parent / "fixtures" / "exchanges.json").read_text(encoding="utf-8"))

# A reply that is just SQ_EOT, and the answer to SQ_EXIT.
EOT = b"\x00\x0c"
EXIT = b"\x00\x38"


class Truncated(Exception):
    pass


class ReplaySocket:
    """Behaves like a socket whose server answers exactly as recorded."""

    def __init__(self, exchanges: list, chunk: int | None = None, cut: int | None = None) -> None:
        self.exchanges = [(bytes.fromhex(a), bytes.fromhex(b)) for a, b in exchanges]
        self.chunk = chunk
        self.cut = cut  # stop after this many reply bytes in all
        self.delivered = 0
        self.index = 0
        self.pending = b""
        self.sent: list[bytes] = []

    def sendall(self, data) -> None:
        data = bytes(data)
        self.sent.append(data)
        if data == EXIT:
            self.pending = EXIT
            return
        assert not self.pending, "a request was sent before the last reply was read"
        assert self.index < len(self.exchanges), f"unexpected request {data.hex()}"
        expected, reply = self.exchanges[self.index]
        assert data == expected, f"request {self.index} differs\n{data.hex()}\n{expected.hex()}"
        self.index += 1
        self.pending = reply

    def recv(self, size: int) -> bytes:
        count = min(size, self.chunk or size)
        if self.cut is not None:
            count = min(count, self.cut - self.delivered)
            if count <= 0:
                return b""  # the server hangs up
        assert self.pending, "the driver waits for bytes the server will never send"
        data, self.pending = self.pending[:count], self.pending[count:]
        self.delivered += len(data)
        return data

    def settimeout(self, value) -> None:
        pass

    def setblocking(self, value) -> None:
        pass

    def close(self) -> None:
        pass


def replay_connection(name: str, **options) -> tuple[Connection, ReplaySocket]:
    entry = RECORDED[name]
    sock = ReplaySocket(entry["exchanges"], **options)
    session = Session(entry["encoding"])
    session.caps = Capabilities(frozenset(entry["capabilities"]))
    session.server_version = entry["server_version"]
    return Connection(SocketTransport(sock), session), sock  # type: ignore[arg-type]


# --------------------------------------------------------------------------- TCP server


def _counted(text: str) -> bytes:
    data = text.encode()
    return struct.pack(">h", len(data) + 1) + data + b"\x00"


def accept_frame(slot_type: int = 2, error: int = 0) -> bytes:
    body = struct.pack(">BBhhh", slot_type, 60, 0, 100, 101)
    body += struct.pack(">i", 61) + _counted("IEEEM") + struct.pack(">h", 108)
    body += b"sqlexec\x00\x00\x00\x00\x00" + _counted("15.0.1.0") + _counted("FAKE") + _counted("sqli")
    body += struct.pack(">iiih", 0, 0, 0, 1) + struct.pack(">hh", 0, 0) + bytes(24)
    if error:
        body += struct.pack(">h6xhhhh", 102, error, 0, 0, 0)
    else:
        body += struct.pack(">h", 127)
    return struct.pack(">h", len(body) + 2) + body


def version_reply(version: str = "15.0.1.0") -> bytes:
    data = version.encode()
    return struct.pack(">hh", 53, len(data)) + data + bytes(len(data) & 1) + EOT


def protocols_reply() -> bytes:
    vector = bytes.fromhex("bdbe9ffe7fbfffefff")
    return struct.pack(">hh", 126, len(vector)) + vector + b"\x00" + EOT


class FakeServer:
    """Accepts connections and logs them in; ``handler(sock, request)`` then answers each
    further request with the bytes to send, or does something worse to the socket."""

    def __init__(self, handler=None, ssl_context: ssl.SSLContext | None = None, pam: list | None = None):
        self.handler = handler or (lambda sock, request: EXIT if request == EXIT else EOT)
        self.ssl_context = ssl_context
        self.pam = pam
        self.requests: list[bytes] = []
        self.answers: list[bytes] = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.clients: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            self.clients.append(sock)
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        try:
            if self.ssl_context:
                sock = self.ssl_context.wrap_socket(sock, server_side=True)
                self.clients.append(sock)
            sock.recv(65536)  # connection request
            sock.sendall(accept_frame())
            sock.recv(65536)  # SQ_PROTOCOLS
            sock.sendall(protocols_reply())
            if self.pam is not None:
                assert sock.recv(65536) == struct.pack(">hh", 128, 12)
                for style, prompt in self.pam:
                    data = prompt.encode()
                    sock.sendall(
                        struct.pack(">hhh", 129, style, len(data)) + data + bytes(len(data) & 1) + EOT
                    )
                    if style in (1, 2):
                        self.answers.append(sock.recv(65536))
                sock.sendall(struct.pack(">h", 127) + EOT)
            sock.recv(65536)  # SQ_VERSION
            sock.sendall(version_reply())
            while True:
                request = sock.recv(65536)
                if not request:
                    return
                self.requests.append(request)
                reply = self.handler(sock, request)
                if reply is None:
                    continue
                sock.sendall(reply)
                if request == EXIT:
                    return
        except (OSError, ssl.SSLError):
            pass

    def close(self) -> None:
        self.listener.close()
        for client in self.clients:
            try:
                client.close()
            except OSError:
                pass

    def __enter__(self) -> FakeServer:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
