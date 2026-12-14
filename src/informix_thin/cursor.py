"""Cursors."""

from __future__ import annotations

from collections import namedtuple
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ._codec import bind as codec_bind
from ._codec import rows as codec_rows
from ._codec.packed import qualifier_name
from ._protocol import lob
from ._protocol import messages as m
from ._protocol import statement as ops
from ._protocol.describe import Column as ColumnInfo
from ._protocol.describe import Statement
from ._sql import bind_named, count_placeholders, leading_words
from .errors import Error, InterfaceError, ProgrammingError
from .types import Blob, Clob, SqlType

if TYPE_CHECKING:
    from .connection import Connection

_STMT_TABLE_CHANGED = -710


class Column(tuple):
    """One entry of ``cursor.description``: the 7-tuple of PEP 249, with the attributes
    ``name``, ``type_code``, ``display_size``, ``internal_size``, ``precision``, ``scale``,
    ``null_ok`` and the Informix ``type_name``."""

    type_name: str

    name = property(lambda self: self[0])
    type_code = property(lambda self: self[1])
    display_size = property(lambda self: self[2])
    internal_size = property(lambda self: self[3])
    precision = property(lambda self: self[4])
    scale = property(lambda self: self[5])
    null_ok = property(lambda self: self[6])

    def __new__(cls, items: tuple, type_name: str = "") -> Column:
        self = super().__new__(cls, items)
        self.type_name = type_name
        return self

    def __getnewargs__(self):
        return tuple(self), self.type_name


def _describe_column(info: ColumnInfo) -> Column:
    precision = scale = None
    type_name = SqlType.NAMES.get(info.type, str(info.type))
    size: int | None = info.length
    if info.type in (SqlType.DECIMAL, SqlType.MONEY):
        precision = info.length >> 8 & 0xFF
        scale = info.length & 0xFF
        if scale == 255:
            scale = None
        size = None
    elif info.type in (SqlType.DATETIME, SqlType.INTERVAL):
        type_name = f"{type_name} {qualifier_name(info.length & 0xFFFF)}"
        size = None
    elif (info.distinct and info.type_name) or (
        info.type in (SqlType.UDTVAR, SqlType.UDTFIXED) and info.type_name
    ):
        type_name = info.type_name
    return Column((info.name, info.type, None, size, precision, scale, info.nullable), type_name)


def dict_row(cursor: Cursor) -> Callable[[list], dict]:
    """Row factory: every row as a ``dict`` keyed by column name."""
    names = [column.name for column in cursor.description or ()]
    return lambda values: dict(zip(names, values, strict=True))


def namedtuple_row(cursor: Cursor) -> Callable[[list], Any]:
    """Row factory: every row as a ``namedtuple``."""
    names = [column.name for column in cursor.description or ()]
    row = namedtuple("Row", names, rename=True)  # type: ignore[misc]
    return row._make


class Cursor:
    """A PEP 249 cursor. Create it with :meth:`Connection.cursor`."""

    arraysize = 1

    def __init__(self, connection: Connection, row_factory: Callable | None = None) -> None:
        self.connection = connection
        self.row_factory = row_factory
        self.description: list[Column] | None = None
        self.rowcount = -1
        self.lastrowid: int | None = None
        self._closed = False
        self._statement: Statement | None = None
        self._columns: list[ColumnInfo] = []  # what the server said about the result's columns
        self._open = False  # a server cursor is open
        self._hold = False
        self._rows: list = []
        self._pos = 0
        self._has_result = False
        self._invalid: str | None = None
        self._make_row: Callable = tuple
        self.rownumber: int | None = None

    # ------------------------------------------------------------------ helpers

    def _check(self) -> None:
        if self._closed:
            raise InterfaceError("the cursor is closed")
        self.connection._check_open()

    def _detach(self) -> None:
        """The connection is closing: forget the server side."""
        self._statement = None
        self._open = False

    def _transaction_ended(self) -> None:
        """COMMIT and ROLLBACK close every cursor that is not WITH HOLD."""
        if not self._open or self._hold:
            return
        self._open = False
        self._invalid = "the result set was closed by commit or rollback"
        self._rows = []
        self._pos = 0
        self._give_back()

    def _give_back(self) -> None:
        statement, self._statement = self._statement, None
        if statement is not None:
            self.connection._checkin(statement)

    def _reset(self) -> None:
        """Drop the previous result (the connection lock is held)."""
        if self._open and self._statement is not None and not self.connection.closed:
            self._open = False
            self.connection._run(ops.close_cursor(self.connection._session, self._statement), "close cursor")
        self._open = False
        self._give_back()
        self.description = None
        self._columns = []
        self.rowcount = -1
        self.rownumber = None
        self._rows = []
        self._pos = 0
        self._has_result = False
        self._invalid = None

    @staticmethod
    def _prepare_params(sql: str, params: Any) -> tuple[str, list]:
        if params is None:
            count = count_placeholders(sql)
            if count:
                raise ProgrammingError(f"the statement has {count} placeholder(s) but no parameters")
            return sql, []
        if isinstance(params, Mapping):
            return bind_named(sql, params)
        if isinstance(params, (str, bytes)) or not isinstance(params, Sequence):
            raise ProgrammingError("parameters must be a sequence or a mapping")
        count = count_placeholders(sql)
        if count != len(params):
            raise ProgrammingError(
                f"the statement has {count} placeholder(s), {len(params)} parameter(s) were given"
            )
        return sql, list(params)

    def _encode(self, values: list) -> list:
        """Encode what can be encoded without the server; smart large objects stay as
        they are until :meth:`_create_lobs`."""
        encoding = self.connection.encoding
        long_row_id = self.connection._session.caps.long_rowid
        return [
            value
            if isinstance(value, (Clob, Blob))
            else codec_bind.encode_value(value, encoding, long_row_id)
            for value in values
        ]

    def _create_lobs(self, binds: list):
        """Store CLOB/BLOB parameters in the server and bind their locators."""
        session = self.connection._session
        for i, value in enumerate(binds):
            if isinstance(value, (Clob, Blob)):
                clob = isinstance(value, Clob)
                data = value.value
                if data is None:
                    binds[i] = lob.null_locator(clob)
                    continue
                if isinstance(data, str):
                    data = data.encode(session.encoding)
                locator = yield from self.connection._routines.create(session, bytes(data))
                binds[i] = lob.locator_value(locator, clob)

    # ------------------------------------------------------------------ execute

    def execute(
        self, operation: str, parameters: Sequence | Mapping | None = None, *, hold: bool = False
    ) -> Cursor:
        """Run a statement. ``hold=True`` keeps a query's cursor open across commit."""
        self._check()
        connection = self.connection
        with connection._lock:
            self._reset()
            self.lastrowid = None
            sql, values = self._prepare_params(operation, parameters)
            binds = self._encode(values)
            words = leading_words(sql)
            try:
                statement, reply = self._execute_once(sql, binds, hold)
            except Error as exc:
                if exc.sqlcode != _STMT_TABLE_CHANGED or connection.closed:
                    raise
                # A table changed under a prepared statement. Nothing was executed, so it
                # is safe to prepare again, once.
                connection._clear_cache()
                statement, reply = self._execute_once(sql, binds, hold)

            session = connection._session
            if words[:1] == ("begin",) and session.in_transaction:
                connection._user_transaction = True
            self._finish_execute(statement, reply, hold)
        return self

    def _execute_once(self, sql: str, binds: list, hold: bool):
        connection = self.connection
        session = connection._session
        holder: list = []

        def run():
            yield from connection._begin_if_needed(sql)
            yield from self._create_lobs(binds)
            statement = yield from connection._checkout(sql, len(binds))
            holder.append(statement)
            if statement.unsupported:
                raise ProgrammingError(statement.unsupported)
            if statement.returns_rows:
                return (
                    yield from ops.open_cursor(
                        session,
                        statement,
                        connection._next_cursor_name(),
                        binds,
                        self._buffer_size(statement),
                        hold,
                        connection._optofc,
                    )
                )
            if statement.type not in m.STMT_CACHEABLE and statement.type not in m.STMT_DML:
                # DDL, DATABASE, SET ...: prepared statements may no longer be valid.
                connection._clear_cache()
            return (yield from ops.execute(session, statement, binds))

        try:
            reply = connection._run(run(), "execute")
        except Error:
            # A statement that failed is not kept: release it with the next request.
            if holder and not connection.closed:
                connection._release_queue.append(holder[0].id)
            raise
        return holder[0], reply

    def _buffer_size(self, statement: Statement) -> int:
        caps = self.connection._session.caps
        size = max(self.connection.fetch_buffer_size, statement.tuple_size, 4096)
        return size if caps.fetch_buffer32 else min(size, 32767)

    def _finish_execute(self, statement: Statement, reply, hold: bool) -> None:
        self._statement = statement
        self._hold = hold and statement.type == 2
        if statement.returns_rows:
            self._columns = statement.columns
            self.description = [_describe_column(c) for c in statement.columns]
            self._has_result = True
            factory = self.row_factory
            self._make_row = factory(self) if factory else tuple
            self.rownumber = 0
            self._open = True
            self._take_rows(reply)
            return
        if statement.type in m.STMT_DML or reply.rows_affected:
            self.rowcount = reply.rows_affected
        if statement.type == 6:
            self.lastrowid = reply.bigserial or reply.serial8 or reply.serial or None
        self._give_back()
        self.connection._autocommit_ansi()

    def _take_rows(self, reply) -> None:
        self._rows = reply.rows
        self._pos = 0
        if reply.closed or not reply.rows:
            self._end_of_rows(server_closed=reply.closed)

    def _end_of_rows(self, server_closed: bool) -> None:
        """Everything has arrived: free the server cursor."""
        statement = self._statement
        if self._open and statement is not None:
            self._open = False
            if not server_closed:
                self.connection._run(ops.close_cursor(self.connection._session, statement), "close cursor")
        # BYTE and TEXT are read through the statement, so keep it while such rows wait.
        columns = statement.columns if statement is not None else []
        if not any(c.type in (SqlType.BYTE, SqlType.TEXT) for c in columns):
            self._give_back()
        self.connection._autocommit_ansi()

    def executemany(self, operation: str, seq_of_parameters: Iterable) -> Cursor:
        """Run a statement once for every set of parameters. ``rowcount`` is the total."""
        self._check()
        connection = self.connection
        with connection._lock:
            self._reset()
            self.lastrowid = None
            sql = operation
            rows = []
            for parameters in seq_of_parameters:
                if parameters is None:
                    raise ProgrammingError("executemany needs a set of parameters for every row")
                sql, values = self._prepare_params(operation, parameters)
                rows.append(self._encode(values))
            if not rows:
                self.rowcount = 0
                return self
            self._run_rows(sql, rows)
        return self

    def _run_rows(self, sql: str, rows: list[list]) -> None:
        """Run a statement once for every row of encoded parameters."""
        connection = self.connection
        with connection._lock:
            self._reset()
            session = connection._session
            holder: list = []

            def run():
                yield from connection._begin_if_needed(sql)
                for binds in rows:
                    yield from self._create_lobs(binds)
                statement = yield from connection._checkout(sql, len(rows[0]))
                holder.append(statement)
                if statement.returns_rows:
                    raise ProgrammingError("executemany cannot run a statement that returns rows")
                return (yield from ops.execute_many(session, statement, rows))

            try:
                total, reply = connection._run(run(), "executemany")
            except Error:
                if holder and not connection.closed:
                    connection._release_queue.append(holder[0].id)
                connection._autocommit_ansi()
                raise
            statement = holder[0]
            self.rowcount = total
            if statement.type == 6:
                self.lastrowid = reply.bigserial or reply.serial8 or reply.serial or None
            connection._checkin(statement)
            connection._autocommit_ansi()

    def callproc(self, procname: str, parameters: Sequence = ()) -> Sequence:
        """Run a stored procedure; its results are read with ``fetch*``."""
        if not all(c.isalnum() or c in "_.:$\"'@" for c in procname):
            raise ProgrammingError(f"not a procedure name: {procname!r}")
        marks = ", ".join("?" * len(parameters))
        self.execute(f"execute procedure {procname}({marks})", parameters)
        return parameters

    # ------------------------------------------------------------------ fetch

    def _check_result(self) -> None:
        self._check()
        if self._invalid:
            raise ProgrammingError(self._invalid)
        if not self._has_result:
            raise ProgrammingError("no result set: the last statement was not a query")

    def _fetch_more(self) -> bool:
        with self.connection._lock:
            if not self._open or self._statement is None:
                return False
            statement = self._statement
            reply = self.connection._run(
                ops.fetch(self.connection._session, statement, self._buffer_size(statement)), "fetch"
            )
            self._take_rows(reply)
            return bool(reply.rows)

    def _resolve_lobs(self, values: list) -> list:
        connection = self.connection
        session = connection._session
        for i, value in enumerate(values):
            if type(value) is not codec_rows.LobRef:
                continue
            kind = value.kind
            if kind in (codec_rows.K_BYTE, codec_rows.K_TEXT):
                if self._statement is None:
                    raise ProgrammingError("the large object can no longer be read")
                operation = lob.fetch_blob(session, self._statement, value.data)
            else:
                operation = connection._routines.read(session, value.data)
            data = connection._run(operation, "fetch large object")
            if kind in (codec_rows.K_TEXT, codec_rows.K_CLOB):
                values[i] = data.decode(session.encoding, "replace")
            else:
                values[i] = data
        return values

    def _next_row(self) -> Any:
        """The next row, or ``None`` at the end."""
        if self._pos >= len(self._rows) and not self._fetch_more():
            if self._statement is not None and not self._open:
                self._give_back()
            return None
        values = self._rows[self._pos]
        self._rows[self._pos] = None
        self._pos += 1
        if any(type(v) is codec_rows.LobRef for v in values):
            with self.connection._lock:
                values = self._resolve_lobs(values)
        self.rownumber = (self.rownumber or 0) + 1
        return self._make_row(values)

    def fetchone(self) -> Any:
        self._check_result()
        return self._next_row()

    def fetchmany(self, size: int | None = None) -> list:
        self._check_result()
        if size is None:
            size = self.arraysize
        found: list = []
        while len(found) < size:
            row = self._next_row()
            if row is None:
                break
            found.append(row)
        return found

    def fetchall(self) -> list:
        self._check_result()
        found: list = []
        row = self._next_row()
        while row is not None:
            found.append(row)
            row = self._next_row()
        return found

    def __iter__(self) -> Cursor:
        return self

    def __next__(self) -> Any:
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

    # ------------------------------------------------------------------ the rest

    def setinputsizes(self, sizes: Any) -> None:
        """Required by PEP 249; nothing to do."""

    def setoutputsize(self, size: int, column: int | None = None) -> None:
        """Required by PEP 249; nothing to do."""

    def close(self) -> None:
        if self._closed:
            return
        with self.connection._lock:
            try:
                if not self.connection.closed:
                    self._reset()
            finally:
                self._closed = True
                self._rows = []

    def __enter__(self) -> Cursor:
        self._check()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __del__(self) -> None:
        # Nothing may be sent from here. The statement is freed with a later request; an
        # open server cursor goes with its statement.
        statement = getattr(self, "_statement", None)
        if statement is not None and not self.connection.closed:
            self.connection._release_queue.append(statement.id)
