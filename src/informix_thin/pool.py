"""A connection pool."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from .connection import Connection, connect
from .errors import Error, InterfaceError, OperationalError


class PoolTimeoutError(OperationalError):
    """No connection became free in time."""


class ConnectionPool:
    """Keeps up to ``max_size`` connections and hands them out one user at a time.

    ::

        pool = ConnectionPool(max_size=5, host="db", server="ol", user="u", password="p",
                              database="stores")
        with pool.connection() as conn:
            conn.cursor().execute("update ...")
            conn.commit()

    What was not committed is rolled back when the connection comes back. Settings made with
    SQL (SET ISOLATION, SET LOCK MODE) stay with the connection: use ``reset`` to undo them.
    """

    def __init__(
        self,
        *,
        max_size: int = 10,
        min_size: int = 0,
        timeout: float = 30.0,
        max_lifetime: float | None = 3600.0,
        check_after_idle: float = 60.0,
        configure: Callable[[Connection], None] | None = None,
        reset: Callable[[Connection], None] | None = None,
        connect_function: Callable[..., Connection] = connect,
        **connect_arguments: Any,
    ) -> None:
        if max_size < 1 or not 0 <= min_size <= max_size:
            raise ValueError("need 0 <= min_size <= max_size and max_size >= 1")
        self.max_size = max_size
        self.min_size = min_size
        self.timeout = timeout
        self.max_lifetime = max_lifetime
        self.check_after_idle = check_after_idle
        self._configure = configure
        self._reset = reset
        self._connect = connect_function
        self._arguments = connect_arguments
        self._changed = threading.Condition()
        self._idle: deque[tuple[Connection, float]] = deque()
        self._size = 0  # idle, in use and being opened
        self._closed = False
        try:
            for _ in range(min_size):
                self._size += 1
                self._idle.append((self._open(), time.monotonic()))
        except BaseException:
            self.close()
            raise

    @property
    def size(self) -> int:
        return self._size

    @property
    def idle(self) -> int:
        return len(self._idle)

    def _open(self) -> Connection:
        """Open one connection for a slot that is already counted."""
        try:
            connection = self._connect(**self._arguments)
        except BaseException:
            self._forget()
            raise
        try:
            if self._configure:
                self._configure(connection)
                connection.commit()
        except BaseException:
            self._discard(connection)
            raise
        return connection

    def _forget(self) -> None:
        with self._changed:
            self._size -= 1
            self._changed.notify()

    def _discard(self, connection: Connection) -> None:
        try:
            connection.close()
        except Exception:
            pass  # one broken connection must not block the pool
        finally:
            self._forget()

    def _healthy(self, connection: Connection, idle_since: float) -> bool:
        if not connection.usable:
            return False
        if self.max_lifetime is not None and time.monotonic() - connection.created_at > self.max_lifetime:
            return False
        if not connection._transport.is_alive():
            return False
        if time.monotonic() - idle_since > self.check_after_idle:
            try:
                connection.ping()
            except Error:
                return False
        return True

    def acquire(self, timeout: float | None = None) -> Connection:
        """Take a connection; give it back with :meth:`release`."""
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            entry = None
            with self._changed:
                while True:
                    if self._closed:
                        raise InterfaceError("the pool is closed")
                    if self._idle:
                        entry = self._idle.pop()  # the most recently used one
                        break
                    if self._size < self.max_size:
                        self._size += 1
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise PoolTimeoutError(
                            f"no connection became free within the timeout (pool size {self.max_size})"
                        )
                    self._changed.wait(remaining)
            # Opening, checking and closing happen outside the pool's lock.
            if entry is None:
                return self._open()
            connection, idle_since = entry
            try:
                if self._healthy(connection, idle_since):
                    return connection
            except BaseException:
                self._discard(connection)
                raise
            self._discard(connection)

    def release(self, connection: Connection) -> None:
        keep = False
        try:
            if connection.usable and not self._closed:
                for cursor in list(connection._cursors):
                    cursor.close()
                connection.rollback()
                if self._reset:
                    self._reset(connection)
                    connection.commit()
                keep = (
                    connection.usable and not connection.in_transaction and connection._transport.is_alive()
                )
        except Error:
            keep = False
        finally:
            with self._changed:
                if keep and not self._closed:
                    self._idle.append((connection, time.monotonic()))
                    self._changed.notify()
                else:
                    keep = False
            if not keep:
                self._discard(connection)

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[Connection]:
        connection = self.acquire(timeout)
        try:
            yield connection
        finally:
            self.release(connection)

    def close(self) -> None:
        """Close the idle connections; those in use are closed when they come back."""
        with self._changed:
            self._closed = True
            idle, self._idle = list(self._idle), deque()
            self._changed.notify_all()
        for connection, _ in idle:
            self._discard(connection)

    def __enter__(self) -> ConnectionPool:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
