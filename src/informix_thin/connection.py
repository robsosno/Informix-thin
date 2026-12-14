"""Connections."""

from __future__ import annotations

import os
import socket
import ssl as _ssl
import sys
import threading
import time
import warnings
import weakref
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from os import PathLike
from typing import Any, TextIO

from . import _unl, errors, sqlhosts
from ._codec import codeset
from ._protocol import messages as m
from ._protocol import statement as ops
from ._protocol.asf import LoginSettings
from ._protocol.describe import Statement
from ._protocol.lob import Routines
from ._protocol.session import PAM_PROMPT_ECHO_ON, PamHandler, Session
from ._sql import leading_words
from ._text import TextFormat
from ._transport.sync import SocketTransport
from ._transport.trace import Trace
from .cursor import Cursor

DEFAULT_PORT = 9088
_NO_BEGIN = frozenset(("begin", "commit", "rollback", "database", "close"))

_NO_TRANSACTION = -256  # the database has no logging
_ALREADY_IN_TRANSACTION = -535  # MODE ANSI: transactions start by themselves

# Code sets of databases found through sysmaster, so each is looked up once per process.
_locale_cache: dict[tuple, str] = {}


def _exit_cursors(cursors) -> None:
    for cursor in list(cursors):
        cursor._detach()


class Connection:
    """A connection to one Informix database. Use :func:`informix_thin.connect`.

    One connection can be shared by threads, which then take turns (``threadsafety = 1``).
    """

    Warning = errors.Warning
    Error = errors.Error
    InterfaceError = errors.InterfaceError
    DatabaseError = errors.DatabaseError
    DataError = errors.DataError
    OperationalError = errors.OperationalError
    IntegrityError = errors.IntegrityError
    InternalError = errors.InternalError
    ProgrammingError = errors.ProgrammingError
    NotSupportedError = errors.NotSupportedError

    def __init__(
        self,
        transport: SocketTransport,
        session: Session,
        *,
        autocommit: bool = False,
        timeout: float | None = None,
        fetch_buffer_size: int = 32767,
        statement_cache_size: int = 50,
        optofc: bool = True,
        row_factory: Callable | None = None,
        database: str | None = None,
        text_format: TextFormat | None = None,
    ) -> None:
        self._transport = transport
        self._session = session
        self._lock = threading.RLock()
        self._autocommit = autocommit
        self.timeout = timeout  #: seconds one operation may take, or None
        self.fetch_buffer_size = fetch_buffer_size
        self.statement_cache_size = statement_cache_size
        self._optofc = optofc
        self.row_factory = row_factory
        self.database = database
        self.text_format = text_format or TextFormat()  #: for unload() and load()
        self._cache: OrderedDict[str, Statement] = OrderedDict()
        self._release_queue: list[int] = []
        self._cursors: weakref.WeakSet[Cursor] = weakref.WeakSet()
        self._cursor_number = 0
        self._transaction_mode = ""  # "", "logged", "nolog" or "ansi"
        self._user_transaction = False
        self._routines = Routines()
        self._pid = os.getpid()
        self._closed = False
        self.created_at = time.monotonic()

    # ------------------------------------------------------------------ properties

    @property
    def closed(self) -> bool:
        return self._closed or self._transport.closed

    @property
    def usable(self) -> bool:
        """False once the connection is closed or must not be reused."""
        return not self.closed and not self._transport.cancel_sent

    @property
    def server_version(self) -> str:
        return self._session.server_version

    @property
    def encoding(self) -> str:
        return self._session.encoding

    @property
    def in_transaction(self) -> bool:
        return self._session.in_transaction

    @property
    def autocommit(self) -> bool:
        return self._autocommit

    @autocommit.setter
    def autocommit(self, value: bool) -> None:
        with self._lock:
            self._check_open()
            if bool(value) == self._autocommit:
                return
            if self._session.in_transaction:
                raise errors.ProgrammingError(
                    "autocommit cannot change during a transaction; commit or rollback first"
                )
            self._autocommit = bool(value)

    # ------------------------------------------------------------------ plumbing

    def _check_open(self) -> None:
        if self.closed:
            raise errors.InterfaceError("the connection is closed", connection_unusable=True)

    def _deadline(self) -> float | None:
        return None if self.timeout is None else time.monotonic() + self.timeout

    def _run(self, operation: Any, label: str, deadline: float | None = None) -> Any:
        """Drive one operation. Anything that leaves the reply half read closes the
        connection."""
        with self._lock:
            if self.closed:
                operation.close()
                self._check_open()
            if os.getpid() != self._pid:
                operation.close()
                raise errors.InterfaceError("a connection cannot be used in a forked process")
            session = self._session
            was_in_transaction = session.in_transaction
            try:
                return self._transport.run(operation, deadline or self._deadline(), label)
            except BaseException as exc:
                if session.in_flight:
                    # The stream stands in an unknown place (Ctrl+C, a lost connection, a
                    # bug): stop the server from working on, and give the connection up.
                    if not isinstance(exc, Exception):
                        self._transport.send_cancel()
                    self._abandon()
                    if isinstance(exc, errors.Error):
                        exc.connection_unusable = True
                raise
            finally:
                if was_in_transaction and not session.in_transaction:
                    self._transaction_ended()

    def _abandon(self) -> None:
        self._closed = True
        self._cache.clear()
        self._release_queue.clear()
        self._session.in_transaction = False
        self._transport.close()

    def _transaction_ended(self) -> None:
        self._user_transaction = False
        for cursor in list(self._cursors):
            cursor._transaction_ended()

    def _next_cursor_name(self) -> str:
        self._cursor_number += 1
        return f"ifxthin_c{self._cursor_number}"

    def _take_releases(self) -> list[int]:
        """The statements set aside to be freed with the next request."""
        ids, self._release_queue = self._release_queue[:], []
        return ids

    def _checkout(self, sql: str, param_count: int):
        """A prepared statement for ``sql`` that nobody else is using."""
        statement = self._cache.pop(sql, None)
        if statement is not None and statement.param_count == param_count:
            return statement
        if statement is not None:
            self._release_queue.append(statement.id)
        return (yield from ops.prepare(self._session, sql, param_count, self._take_releases()))

    def _checkin(self, statement: Statement) -> None:
        """Keep a statement for the next execution, or set it aside for release."""
        if self.closed:
            return
        if (
            self.statement_cache_size > 0
            and statement.type in m.STMT_CACHEABLE
            and statement.sql not in self._cache
        ):
            self._cache[statement.sql] = statement
            while len(self._cache) > self.statement_cache_size:
                _, oldest = self._cache.popitem(last=False)
                self._release_queue.append(oldest.id)
        else:
            self._release_queue.append(statement.id)

    def _clear_cache(self) -> None:
        self._release_queue.extend(s.id for s in self._cache.values())
        self._cache.clear()

    def _begin_if_needed(self, sql: str):
        """PEP 249 wants autocommit off; a logged Informix database then needs BEGIN WORK
        before the first statement (protocol generator)."""
        session = self._session
        if self._autocommit or session.in_transaction or self._transaction_mode in ("nolog", "ansi"):
            return
        words = leading_words(sql)
        if words and (words[0] in _NO_BEGIN or words[1:] == ("database",)):
            return
        try:
            yield from ops.begin(session)
            self._transaction_mode = "logged"
        except errors.Error as exc:
            if exc.sqlcode == _NO_TRANSACTION:
                self._transaction_mode = "nolog"
            elif exc.sqlcode == _ALREADY_IN_TRANSACTION:
                self._transaction_mode = "ansi"
            else:
                raise

    def _autocommit_ansi(self) -> None:
        """In a MODE ANSI database the server opens a transaction by itself; with
        autocommit on, close it again."""
        if self._autocommit and self._session.in_transaction and not self._user_transaction:
            self._run(ops.commit(self._session), "commit")

    # ------------------------------------------------------------------ PEP 249

    def cursor(self, row_factory: Callable | None = None) -> Cursor:
        self._check_open()
        cursor = Cursor(self, row_factory or self.row_factory)
        self._cursors.add(cursor)
        return cursor

    def commit(self) -> None:
        with self._lock:
            self._check_open()
            if self._session.in_transaction:
                self._run(ops.commit(self._session), "commit")
                self._transaction_ended()

    def rollback(self) -> None:
        with self._lock:
            self._check_open()
            if self._session.in_transaction:
                self._run(ops.rollback(self._session), "rollback")
                self._transaction_ended()

    # ------------------------------------------------------------------ text files

    def unload(
        self,
        operation: str,
        file: str | PathLike | TextIO,
        parameters: Sequence | Mapping | None = None,
        *,
        delimiter: str = "|",
        text_format: TextFormat | None = None,
        encoding: str = "utf-8",
        hold: bool = False,
        batch_size: int = 10_000,
        on_batch: Callable[[int], object] | None = None,
    ) -> int:
        """Write the result of a query to a text file, as UNLOAD does, and return the number
        of rows.

        Character, numeric, DATE, DATETIME, INTERVAL and BOOLEAN columns are supported; any
        other type raises ``NotSupportedError``. An existing file is replaced, but not when
        the statement itself fails.

        :param operation: a SELECT, or a routine that returns rows.
        :param file: a path, or an object open for writing text; open that with
            ``newline="\\n"``. It is not closed.
        :param text_format: the date and number formats; by default those of the connection.
        :param encoding: the encoding of the file when ``file`` is a path.
        :param hold: keep reading when ``on_batch`` commits.
        :param on_batch: called with the number of rows so far after every ``batch_size``
            rows, not after an incomplete last batch. What it raises stops the unload.
        """
        return _unl.unload(
            self,
            operation,
            file,
            parameters,
            delimiter=delimiter,
            text_format=text_format or self.text_format,
            encoding=encoding,
            hold=hold,
            batch_size=batch_size,
            on_batch=on_batch,
        )

    def load(
        self,
        table: str,
        file: str | PathLike | TextIO,
        columns: Sequence[str] | None = None,
        *,
        delimiter: str = "|",
        text_format: TextFormat | None = None,
        encoding: str = "utf-8",
        batch_size: int = 10_000,
        on_batch: Callable[[int], object] | None = None,
    ) -> int:
        """Insert every record of a text file into a table, as LOAD does, and return their
        number. A failure raises :class:`LoadError`, which names the record.

        Nothing is committed here. Call :meth:`commit` afterwards or, to load a large file in
        portions, also from ``on_batch``.

        :param table: the table as written in SQL. It becomes part of the statement, like
            ``columns``: never take them from untrusted input.
        :param file: a path, or an object open for reading text; open that with
            ``newline="\\n"``. It is not closed.
        :param columns: the columns the fields belong to, in the order of the file; by
            default all columns of the table.
        :param text_format: the date and number formats; by default those of the connection.
        :param encoding: the encoding of the file when ``file`` is a path.
        :param on_batch: called with the number of rows so far after every ``batch_size``
            rows, once the server has accepted them; not after an incomplete last batch.
            What it raises stops the load.
        """
        return _unl.load(
            self,
            table,
            file,
            columns,
            delimiter=delimiter,
            text_format=text_format or self.text_format,
            encoding=encoding,
            batch_size=batch_size,
            on_batch=on_batch,
        )

    def cancel(self) -> None:
        """Interrupt the statement that is running in another thread. It fails with
        SQL error -213."""
        self._transport.cancel_if_running()

    def ping(self, timeout: float = 10.0) -> None:
        """Raise if the server does not answer."""
        with self._lock:
            self._check_open()

            def operation():
                statement = yield from ops.prepare(
                    self._session, "select tabid from systables where tabid = 1", 0
                )
                yield from ops.release(self._session, [statement.id])

            self._run(operation(), "ping", time.monotonic() + timeout)

    def close(self) -> None:
        """Close the connection. A transaction that was not committed is rolled back."""
        if self._closed:
            return
        forked = os.getpid() != self._pid
        with self._lock:
            _exit_cursors(self._cursors)
            if not forked and not self._transport.closed and not self._session.in_flight:
                try:
                    if self._session.in_transaction:
                        self._transport.run(ops.rollback(self._session), time.monotonic() + 10, "rollback")
                    self._transport.run(ops.goodbye(self._session), time.monotonic() + 5, "exit")
                except errors.Error:
                    pass  # the server may hang up without answering; we are leaving anyway
            self._closed = True
            self._cache.clear()
            self._release_queue.clear()
            self._transport.close()

    def __enter__(self) -> Connection:
        self._check_open()
        return self

    def __exit__(self, *exc_info: object) -> None:
        # Nothing is committed implicitly: close() rolls back what commit() did not save.
        self.close()

    def __del__(self) -> None:
        transport = getattr(self, "_transport", None)
        if transport is None or self._closed or transport.closed:
            return
        # Nothing may be sent from here: it can run in the middle of another exchange.
        warnings.warn(f"unclosed informix_thin connection {self!r}", ResourceWarning, stacklevel=2)
        transport.close()


def _default_application() -> str:
    name = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "python"
    return f"informix-thin:{name}"


def _password_handler(user: str, password: str) -> PamHandler:
    def answer(prompt: str, style: int) -> str:
        return user if style == PAM_PROMPT_ECHO_ON else password

    return answer


def connect(
    host: str | None = None,
    port: int | None = None,
    *,
    server: str,
    user: str,
    password: str,
    database: str | None = None,
    authentication: str | None = None,
    pam_handler: PamHandler | None = None,
    ssl: bool | _ssl.SSLContext | None = None,
    ssl_ca_file: str | None = None,
    trust_server_certificate: bool = False,
    db_locale: str | None = None,
    discover_locale: bool = True,
    env: dict[str, str] | None = None,
    login_timeout: float | None = 30.0,
    timeout: float | None = None,
    keepalive: bool = False,
    autocommit: bool = False,
    trim_char: bool = False,
    fetch_buffer_size: int = 32767,
    statement_cache_size: int = 50,
    large_row_formats: bool = True,
    optofc: bool = True,
    application_name: str | None = None,
    sqlhosts_file: str | None = None,
    trace: str | None = None,
    row_factory: Callable | None = None,
) -> Connection:
    """Open a connection.

    :param host: server host name; leave out to look ``server`` up in sqlhosts.
    :param server: the Informix server name (INFORMIXSERVER).
    :param database: database to open; ``None`` connects without one.
    :param authentication: ``"password"`` (default) or ``"pam"`` for a PAM listener.
    :param ssl: ``True`` or an ``SSLContext`` for an ``onsocssl`` listener.
    :param db_locale: DB_LOCALE, for example ``en_US.utf8``. When left out it is read from
        ``sysmaster`` (one extra connection per database and process).
    :param env: further session variables such as ``DBDATE`` or ``DELIMIDENT``.
    :param login_timeout: seconds for the whole login.
    :param timeout: seconds one statement or fetch may take before it is cancelled.
    :param autocommit: commit every statement by itself; off, as PEP 249 asks.
    :param trim_char: strip the trailing blanks of CHAR values.
    :param trace: file for a hex dump of the traffic (or set ``INFORMIX_THIN_TRACE``).
    """
    if not server:
        raise errors.ProgrammingError("server (the INFORMIXSERVER name) is required")
    if not user:
        raise errors.ProgrammingError("user is required")
    if password is None:
        raise errors.ProgrammingError("password is required")
    deadline = None if login_timeout is None else time.monotonic() + login_timeout

    group = False
    if host is None:
        endpoint = sqlhosts.resolve(server, sqlhosts_file)
        host, group = endpoint.host, endpoint.group
        port = port or endpoint.port
        if ssl is None:
            ssl = endpoint.ssl
        if authentication is None and endpoint.pam:
            authentication = "pam"
    port = port or DEFAULT_PORT
    authentication = (authentication or ("pam" if pam_handler else "password")).lower()
    if authentication not in ("password", "pam"):
        raise errors.ProgrammingError("authentication must be 'password' or 'pam'")

    if db_locale is None and env:
        db_locale = env.get("DB_LOCALE")
    if db_locale is None and database and discover_locale and database.lower() != "sysmaster":
        db_locale = _discover_locale(
            (host, port, server, database),
            dict(
                host=host,
                port=port,
                server=server,
                user=user,
                password=password,
                authentication=authentication,
                pam_handler=pam_handler,
                ssl=ssl,
                ssl_ca_file=ssl_ca_file,
                trust_server_certificate=trust_server_certificate,
                login_timeout=None if deadline is None else max(0.001, deadline - time.monotonic()),
                env={k: v for k, v in (env or {}).items() if k != "DB_LOCALE"},
                trace=trace,
            ),
            database,
        )
    encoding = codeset.DEFAULT_ENCODING
    if db_locale:
        found = codeset.encoding_for(db_locale)
        if found is None:
            raise errors.NotSupportedError(f"unknown code set in DB_LOCALE {db_locale!r}")
        encoding = found

    ssl_context = None
    if ssl:
        if isinstance(ssl, _ssl.SSLContext):
            ssl_context = ssl
        else:
            ssl_context = _ssl.create_default_context(cafile=ssl_ca_file)
            if trust_server_certificate:
                ssl_context.check_hostname = False
                ssl_context.verify_mode = _ssl.CERT_NONE

    variables = dict(env or {})
    if db_locale:
        variables["DB_LOCALE"] = db_locale
    variables.setdefault("DBPATH", ".")
    variables.setdefault("IFX_UPDDESC", "1")
    # A PAM listener rejects a client that does not announce this (-1809).
    variables["CLNT_PAM_CAPABLE"] = "1"

    settings = LoginSettings(
        server=server,
        user=user,
        password=password,
        database=database,
        env=variables,
        host_name=socket.gethostname(),
        process_id=os.getpid(),
        thread_id=threading.get_ident(),
        directory=os.getcwd(),
        application=application_name or _default_application(),
        sqlhosts_group=group,
    )

    handler = None
    if authentication == "pam":
        handler = pam_handler or _password_handler(user, password)

    trace = trace or os.environ.get("INFORMIX_THIN_TRACE")
    tracer = None
    if trace:
        tracer = Trace(trace)
        tracer.secrets = (password.encode(encoding, "replace"),)
    session = Session(encoding, trim_char)
    try:
        transport = SocketTransport.open(host, port, deadline, ssl_context, keepalive, tracer)
    except BaseException:
        if tracer:
            tracer.close()
        raise
    try:
        transport.run(session.login(settings, handler, large_row_formats), deadline, "login")
    except BaseException:
        transport.close()
        raise
    if tracer:
        tracer.login = False

    return Connection(
        transport,
        session,
        autocommit=autocommit,
        timeout=timeout,
        fetch_buffer_size=fetch_buffer_size,
        statement_cache_size=statement_cache_size,
        optofc=optofc,
        row_factory=row_factory,
        database=database,
        text_format=TextFormat.from_env(env or {}),
    )


def _discover_locale(key: tuple, options: dict, database: str) -> str | None:
    """The database's DB_LOCALE from sysmaster:sysdbslocale. Best effort."""
    cached = _locale_cache.get(key)
    if cached:
        return cached
    try:
        helper = connect(database="sysmaster", autocommit=True, **options)
    except errors.OperationalError as exc:
        if exc.sqlcode == -908:  # the real connection could only fail the same way
            raise
        return None
    except errors.Error:
        return None
    try:
        cursor = helper.cursor()
        cursor.execute("select trim(dbs_collate) from sysdbslocale where trim(dbs_dbsname) = ?", (database,))
        row = cursor.fetchone()
    except errors.Error:
        return None
    finally:
        helper.close()
    locale = row[0].strip() if row and row[0] else None
    if locale and codeset.encoding_for(locale) is None:
        warnings.warn(f"unknown database code set {locale!r}; using Latin-1", stacklevel=3)
        return None
    if locale:
        _locale_cache[key] = locale
    return locale
