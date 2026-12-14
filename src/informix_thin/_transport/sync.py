"""A blocking socket that drives the protocol generators.

Waiting is done in short slices: that keeps the deadline exact, and lets ``Ctrl+C``
through on Windows.
"""

from __future__ import annotations

import socket
import ssl
import threading
import time
from typing import Any

from ..errors import OperationalError, QueryTimeoutError
from .trace import Trace

_SLICE = 0.1
_RECEIVE_SIZE = 1 << 16
#: How long the server gets to answer a cancel before the connection is given up.
CANCEL_GRACE = 5.0
_CANCEL_BYTE = b"B"


class SocketTransport:
    def __init__(self, sock: socket.socket, trace: Trace | None = None) -> None:
        self.sock = sock
        self.trace = trace
        self.cancel_sent = False  #: such a connection must not be reused
        self.closed = False
        self._lock = threading.Lock()
        self._running = False

    @classmethod
    def open(
        cls,
        host: str,
        port: int,
        deadline: float | None,
        ssl_context: ssl.SSLContext | None = None,
        keepalive: bool = False,
        trace: Trace | None = None,
    ) -> SocketTransport:
        timeout = None if deadline is None else max(0.001, deadline - time.monotonic())
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if keepalive:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            if ssl_context is not None:
                if deadline is not None:
                    sock.settimeout(max(0.001, deadline - time.monotonic()))
                sock = ssl_context.wrap_socket(sock, server_hostname=host)
            sock.settimeout(_SLICE)
        except (OSError, ssl.SSLError) as exc:
            if sock is not None:
                sock.close()
            what = "TLS handshake with" if isinstance(exc, ssl.SSLError) else "cannot connect to"
            raise OperationalError(f"[SQL -908] {what} {host}:{port}: {exc}", -908) from exc
        return cls(sock, trace)

    # ------------------------------------------------------------------ driving

    def run(self, operation: Any, deadline: float | None = None, label: str = "") -> Any:
        """Drive one protocol generator to its end and return its result."""
        if self.closed:
            operation.close()
            raise OperationalError("the connection is closed", connection_unusable=True)
        if self.trace:
            self.trace.start(label)
        state = [deadline, False]  # deadline, timed out
        reply: Any = None
        error: BaseException | None = None
        with self._lock:
            self._running = True
        try:
            while True:
                try:
                    if error is not None:
                        request = operation.throw(error)
                        error = None
                    else:
                        request = operation.send(reply)
                except StopIteration as stop:
                    return stop.value
                try:
                    if type(request) is int:
                        reply = self._receive(state)
                    else:
                        self._send(request, state)
                        reply = None
                except BaseException as exc:
                    error = exc
        except BaseException as exc:
            if state[1] and getattr(exc, "sqlcode", 0) == -213:
                raise QueryTimeoutError(
                    "the statement did not finish in time and was cancelled", -213
                ) from exc
            raise
        finally:
            with self._lock:
                self._running = False

    def _expired(self, state: list) -> None:
        """The deadline passed: ask the server to stop, then give it a short grace time."""
        if state[1]:
            raise QueryTimeoutError(
                "the statement did not finish in time and the server did not answer the cancel",
                -213,
                connection_unusable=True,
            )
        state[1] = True
        state[0] = time.monotonic() + CANCEL_GRACE
        self.send_cancel()

    def _receive(self, state: list) -> bytes:
        while True:
            try:
                data = self.sock.recv(_RECEIVE_SIZE)
            except (TimeoutError, ssl.SSLWantReadError):
                if state[0] is not None and time.monotonic() >= state[0]:
                    self._expired(state)
                continue
            except OSError as exc:
                raise OperationalError(
                    f"[SQL -908] the connection to the server was lost: {exc}",
                    -908,
                    connection_unusable=True,
                ) from exc
            if not data:
                raise OperationalError(
                    "[SQL -908] the server closed the connection", -908, connection_unusable=True
                )
            if self.trace:
                self.trace.dump("<", data)
            return data

    def _send(self, data: bytes, state: list) -> None:
        if self.trace:
            self.trace.dump(">", data)
        try:
            if state[0] is None:
                self.sock.settimeout(None)
            else:
                self.sock.settimeout(max(_SLICE, state[0] - time.monotonic()))
            self.sock.sendall(data)
            self.sock.settimeout(_SLICE)
        except OSError as exc:
            raise OperationalError(
                f"[SQL -908] could not send to the server: {exc}", -908, connection_unusable=True
            ) from exc

    # ------------------------------------------------------------------ control

    def send_cancel(self) -> None:
        """Interrupt the running statement with one byte of TCP urgent data."""
        with self._lock:
            self._send_urgent()

    def cancel_if_running(self) -> bool:
        """For another thread. A cancel that arrives between two statements would hit the
        next one, so the check and the send happen under one lock."""
        with self._lock:
            if not self._running:
                return False
            self._send_urgent()
            return True

    def _send_urgent(self) -> None:
        if self.closed:
            return
        self.cancel_sent = True
        try:
            # SSLSocket.send() takes no flags: go to the raw socket underneath.
            socket.socket.send(self.sock, _CANCEL_BYTE, socket.MSG_OOB)
        except OSError:
            pass

    def is_alive(self) -> bool:
        """The server never speaks first, so readable data on an idle connection means
        that it is broken or that the two ends lost step."""
        if self.closed:
            return False
        try:
            self.sock.setblocking(False)
            try:
                if isinstance(self.sock, ssl.SSLSocket):
                    # TLS may have its own messages waiting, so readability says nothing.
                    self.sock.recv(1)
                else:
                    self.sock.recv(1, socket.MSG_PEEK)
                return False
            except (BlockingIOError, ssl.SSLWantReadError):
                return True
            finally:
                self.sock.settimeout(_SLICE)
        except OSError:
            return False

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.sock.close()
            except OSError:
                pass
        if self.trace:
            self.trace.close()
