"""The statement pipeline: prepare, execute, cursors, transactions.

Every function is a protocol generator working on one :class:`Session`.
"""

from __future__ import annotations

from .._codec.bind import BindValue, write_bind
from .._codec.wire import Writer
from ..errors import Error, ProtocolError
from ..types import SqlType
from . import messages as m
from .describe import Statement
from .session import Reply, Session
from .stream import Proto

#: Requests are cut at about this size, so both ends never wait for each other.
_BATCH_BYTES = 32000


def _text(w: Writer, session: Session, sql: str) -> None:
    data = sql.encode(session.encoding)
    if session.caps.long_text:
        w.int32(len(data))
    else:
        if len(data) > 32767:
            raise Error("the statement text is longer than this server accepts")
        w.int16(len(data))
    w.padded(data)


def _statement_id(w: Writer, statement_id: int) -> None:
    w.int16(m.ID)
    w.int16(statement_id)


def release_prefix(w: Writer, statement_ids: list[int]) -> None:
    """Free statements that are no longer used, ahead of another request."""
    for statement_id in statement_ids:
        _statement_id(w, statement_id)
        w.int16(m.RELEASE)


def prepare(
    session: Session, sql: str, param_count: int, release_ids: list[int] | None = None
) -> Proto[Statement]:
    """Prepare and describe a statement; statements to free travel in the same request."""
    w = session.writer()
    release_prefix(w, release_ids or [])
    w.int16(m.PREPARE)
    w.int16(param_count)
    _text(w, session, sql)
    w.int16(m.NDESCRIBE)
    w.int16(m.WANTDONE)
    reply = yield from session.exchange(w, check=False)
    if reply.error is not None:
        raise reply.error
    if reply.statement is None:
        raise ProtocolError("the server did not describe the prepared statement", -408)
    reply.statement.sql = sql
    reply.statement.param_count = param_count
    return reply.statement


def execute_immediate(session: Session, sql: str) -> Proto[Reply]:
    w = session.writer()
    w.int16(m.COMMAND)
    w.int16(0)
    _text(w, session, sql)
    w.int16(m.NDESCRIBE)
    w.int16(m.EXECUTE)
    w.int16(m.RELEASE)
    return (yield from session.exchange(w))


def execute(session: Session, statement: Statement, binds: list[BindValue]) -> Proto[Reply]:
    w = session.writer()
    _statement_id(w, statement.id)
    if binds:
        write_bind(w, binds)
    w.int16(m.EXECUTE)
    return (yield from session.exchange(w))


def execute_many(
    session: Session, statement: Statement, rows: list[list[BindValue]]
) -> Proto[tuple[int, Reply]]:
    """Run one prepared statement for every row of parameters, one request of about 32 kB
    on the way at a time. Returns the total row count and the last reply."""
    total = 0
    done = 0
    index = 0
    reply = Reply()
    count = len(rows)
    while index < count:
        w = session.writer()
        _statement_id(w, statement.id)
        sent = 0
        while index < count and (not sent or len(w) < _BATCH_BYTES):
            if rows[index]:
                write_bind(w, rows[index])
            w.int16(m.EXECUTE)
            index += 1
            sent += 1
        reply = yield from session.exchange(w, check=False)
        total += sum(reply.done)
        if reply.error is not None:
            # Every row before the failing one has answered with its own SQ_DONE.
            failed = done + len(reply.done)
            reply.error.row_index = failed
            reply.error.args = (f"{reply.error.args[0]} (row {failed} of executemany)",)
            raise reply.error
        done += sent
    return total, reply


def _cursor_request(
    session: Session, statement: Statement, cursor: str, binds: list[BindValue], hold: bool
) -> Writer:
    w = session.writer()
    _statement_id(w, statement.id)
    w.int16(m.CURNAME)
    w.char(cursor)
    if binds:
        write_bind(w, binds)
    if hold and statement.type != m.STMT_EXECPROC:
        w.int16(m.HOLD)
    w.int16(m.OPEN)
    return w


def _return_types(w: Writer, statement: Statement) -> None:
    """SQ_RETTYPE: how this client wants each column of a variable-width row."""
    w.int16(m.RETTYPE)
    w.int16(1)  # fetch
    w.int16(len(statement.columns))
    for column in statement.columns:
        code = column.type
        variable = code in (
            SqlType.LVARCHAR,
            SqlType.CLOB,
            SqlType.BLOB,
            SqlType.JSON,
            SqlType.BSON,
            SqlType.BOOLEAN,
            SqlType.ROW,
            SqlType.SET,
            SqlType.MULTISET,
            SqlType.LIST,
            SqlType.COLLECTION,
            SqlType.UDTVAR,
            SqlType.UDTFIXED,
        )
        if variable:
            xid = column.source_type if column.distinct else column.extended_id
            w.int16({3: 46, 4: 47, 1: 43, 5: 45}.get(xid, 44))
            w.char(column.owner)
            w.char(column.type_name)
        else:
            w.int16(code)
        w.int32(column.length)


def _fetch_request(w: Writer, session: Session, buffer_size: int) -> None:
    w.int16(m.NFETCH)
    if session.caps.fetch_buffer32:
        w.int32(buffer_size)
    else:
        w.int16(min(buffer_size, 32767))
    if session.caps.fetch_array:
        w.int16(0)


def open_cursor(
    session: Session,
    statement: Statement,
    cursor: str,
    binds: list[BindValue],
    buffer_size: int,
    hold: bool = False,
    merge_fetch: bool = True,
) -> Proto[Reply]:
    """Open a cursor and fetch the first buffer. With variable-width rows the reference
    driver can merge both into one request ("OPTOFC")."""
    w = _cursor_request(session, statement, cursor, binds, hold)
    if statement.walk and not merge_fetch:
        yield from session.exchange(w)
        w = session.writer()
        _statement_id(w, statement.id)
    else:
        _statement_id(w, statement.id)
    if statement.walk:
        _return_types(w, statement)
    _fetch_request(w, session, buffer_size)
    return (yield from session.exchange(w, Reply(statement)))


def fetch(session: Session, statement: Statement, buffer_size: int) -> Proto[Reply]:
    w = session.writer()
    _statement_id(w, statement.id)
    _fetch_request(w, session, buffer_size)
    return (yield from session.exchange(w, Reply(statement)))


def close_cursor(session: Session, statement: Statement) -> Proto[None]:
    w = session.writer()
    _statement_id(w, statement.id)
    w.int16(m.CLOSE)
    yield from session.exchange(w)


def release(session: Session, statement_ids: list[int]) -> Proto[None]:
    w = session.writer()
    release_prefix(w, statement_ids)
    yield from session.exchange(w)


def begin(session: Session) -> Proto[None]:
    w = session.writer()
    w.int16(m.BEGIN)
    yield from session.exchange(w)
    session.in_transaction = True


def commit(session: Session) -> Proto[None]:
    w = session.writer()
    w.int16(m.CMMTWORK)
    yield from session.exchange(w)
    session.in_transaction = False


def rollback(session: Session) -> Proto[None]:
    w = session.writer()
    w.int16(m.RBACKWORK)
    w.int16(0)  # savepoint word: 0 rolls back everything; leaving it out hangs both ends
    yield from session.exchange(w)
    session.in_transaction = False


def goodbye(session: Session) -> Proto[None]:
    """Orderly disconnect: SQ_EXIT, answered by SQ_EXIT."""
    w = session.writer()
    w.int16(m.EXIT)
    session.in_flight = True
    yield bytes(w.buf)
    stream = session.stream
    while True:
        code = yield from stream.int16()
        if code != m.XACTSTAT:
            return
        yield from stream.read(6)
