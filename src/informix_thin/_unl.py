"""UNLOAD and LOAD: text files with one record per line and a delimiter after every field,
as ``dbaccess`` writes and reads them.

SQL NULL is an empty field, an empty string is a backslash and a blank. A backslash precedes
the delimiter, a backslash and a newline that belong to a value.

The entry points are :meth:`Connection.unload` and :meth:`Connection.load`.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from os import PathLike
from typing import TYPE_CHECKING, Any, TextIO

from ._codec.bind import NULL, BindValue, encode_value
from ._codec.packed import FLOATING_SCALE, encode_datetime
from ._protocol.describe import Column
from ._text import (
    TextFormat,
    bigint_parser,
    date_formatter,
    date_parser,
    datetime_formatter,
    datetime_parser,
    format_decimal,
    format_float,
    interval_formatter,
    interval_parser,
    number_parser,
    parse_float,
    parse_integer,
)
from .errors import DataError, Error, LoadError, NotSupportedError, ProgrammingError
from .types import SqlType

if TYPE_CHECKING:
    from .connection import Connection

#: Rows handed over at a time; the protocol layer cuts them into requests of about 32 kB.
_CHUNK_ROWS = 1000

_TABLE_LOCKED = -113  # ISAM: the server refuses whichever row comes first

_Parser = Callable[[str], Any]
_Formatter = Callable[[Any], str]


# --------------------------------------------------------------------------- columns


def _text_parser(limit: int, encoding: str, padded: bool) -> _Parser:
    # The server cuts a value that is too long without saying so.
    def parse(text: str) -> BindValue:
        bind = encode_value(text.rstrip(" ") if padded else text, encoding)
        size = len(bind.data or b"") - 2 if bind.blob is None else len(bind.blob)
        if size > limit:
            raise DataError(f"The text has {size} bytes, the column takes at most {limit}.", -1279)
        return bind

    return parse


def _parse_boolean(text: str) -> bool | None:
    text = text.strip().lower()
    if text not in ("", "t", "f"):
        raise DataError("A BOOLEAN is written as 't' or 'f'.")
    return text == "t" if text else None


def column_text(column: Column, fmt: TextFormat, encoding: str) -> tuple[_Formatter, _Parser]:
    """How a column is written to a file and read from it. This is the only place that says
    which types a file can carry.

    The formatter takes a fetched value that is not ``None`` and returns its text before
    escaping; the parser returns a value or an encoded :class:`BindValue`.
    """
    kind = column.type
    qual = column.length & 0xFFFF
    if kind in (SqlType.CHAR, SqlType.NCHAR):
        return lambda value: value.rstrip(" "), _text_parser(column.length, encoding, True)
    if kind in (SqlType.VARCHAR, SqlType.NVARCHAR):  # (minimum << 8) | maximum
        return str, _text_parser(column.length & 0xFF, encoding, False)
    if kind == SqlType.LVARCHAR:
        return str, _text_parser(column.length if column.length > 0 else 32767, encoding, False)
    if kind == SqlType.SMALLINT:
        return str, lambda text: parse_integer(text, 0x7FFF)
    if kind in (SqlType.INT, SqlType.SERIAL):
        return str, lambda text: parse_integer(text, 0x7FFFFFFF)
    if kind in (SqlType.INT8, SqlType.SERIAL8, SqlType.BIGINT, SqlType.BIGSERIAL):
        return str, bigint_parser(fmt)
    if kind in (SqlType.DECIMAL, SqlType.MONEY):
        floating = column.length & 0xFF == FLOATING_SCALE
        return lambda value: format_decimal(value, floating, fmt), number_parser(fmt)
    if kind in (SqlType.FLOAT, SqlType.SMALLFLOAT):
        single = kind == SqlType.SMALLFLOAT
        return lambda value: format_float(value, single, fmt), lambda text: parse_float(text, single, fmt)
    if kind == SqlType.BOOLEAN:
        return lambda value: "t" if value else "f", _parse_boolean
    if kind == SqlType.DATE:
        return date_formatter(fmt), date_parser(fmt)
    if kind == SqlType.DATETIME:
        parse_datetime = datetime_parser(qual, fmt)

        def parse(text: str) -> BindValue | None:
            value = parse_datetime(text)
            if value is None:
                return None
            data, _ = encode_datetime(value, qual)
            return BindValue(SqlType.DATETIME, data, qual)

        return datetime_formatter(qual, fmt), parse
    if kind == SqlType.INTERVAL:
        return interval_formatter(qual), interval_parser(qual)
    name = column.type_name or SqlType.NAMES.get(kind, str(kind))
    raise NotSupportedError(f"column '{column.name}' ({name}) cannot be unloaded or loaded as a text field")


# --------------------------------------------------------------------------- the file


def _check_options(delimiter: str, batch_size: int) -> None:
    if len(delimiter) != 1 or delimiter in "\\\r\n0123456789abcdefABCDEF":
        raise ProgrammingError(
            "the delimiter must be one character, not a backslash, a newline or a hexadecimal digit"
        )
    if batch_size <= 0:
        raise ProgrammingError("batch_size must be positive")


def _open(file: str | PathLike | TextIO, mode: str, encoding: str) -> Any:
    """A context manager with the open file; a file object of the caller stays open."""
    if not isinstance(file, (str, PathLike)):
        return nullcontext(file)
    if mode == "r" and codecs.lookup(encoding).name == "utf-8":
        encoding = "utf-8-sig"  # skip a byte order mark
    # Only "\n" ends a line, also on Windows; a "\r" may belong to a value.
    return open(file, mode, encoding=encoding, newline="\n")


def _odd_backslashes(text: str) -> bool:
    return (len(text) - len(text.rstrip("\\"))) % 2 == 1


def _lines(file: TextIO) -> Iterator[str]:
    """Records without the newline that ends them; escaped newlines stay inside."""
    pieces: list[str] = []
    while True:
        line = file.readline()
        # A file opened with newline="" also stops at a lone "\r".
        while line and not line.endswith("\n"):
            more = file.readline()
            if not more:
                break
            line += more
        if not line:
            if pieces:
                yield "".join(pieces)
            return
        body = line.removesuffix("\n")
        bare = body.removesuffix("\r")
        if _odd_backslashes(bare):
            if body is not line:
                pieces.append(line)  # an escaped newline
                continue
            bare = body  # the end of the file: a "\r" here is escaped
        if pieces:
            pieces.append(bare)
            bare = "".join(pieces)
            pieces.clear()
        yield bare


def read_records(file: TextIO, delimiter: str) -> Iterator[list[str | None]]:
    """The records of a file; ``None`` is SQL NULL. Empty lines are skipped."""
    mark = re.escape(delimiter)
    field = re.compile(rf"((?:[^{mark}\\]+|\\(?:\r\n|.|\Z))*)({mark}|\Z)", re.DOTALL)
    escaped = re.compile(r"\\(\r\n|.|\Z)", re.DOTALL)

    def unescape(match: re.Match) -> str:
        text = match.group(1)
        return "\n" if text == "\r\n" else text or "\\"

    for line in _lines(file):
        if "\\" not in line:
            parts = line.split(delimiter)
            if not parts[-1]:
                parts.pop()  # the delimiter after the last field; without it the field counts too
            if parts:
                yield [part or None for part in parts]
            continue
        fields: list[str | None] = []
        pos = 0
        while pos < len(line):
            match = field.match(line, pos)
            assert match is not None
            pos = match.end()
            raw = match.group(1)
            fields.append("" if raw == "\\ " else escaped.sub(unescape, raw) if raw else None)
        yield fields


def _escape(text: str, delimiter: str) -> str:
    if not text:
        return "\\ "  # an empty string; nothing at all would be NULL
    if "\\" in text:
        text = text.replace("\\", "\\\\")
    if delimiter in text:
        text = text.replace(delimiter, "\\" + delimiter)
    if "\n" in text:
        text = text.replace("\n", "\\\n")
    return text


# --------------------------------------------------------------------------- UNLOAD


def _plain_row(cursor: object) -> Callable[[list], list]:
    return lambda values: values


def unload(
    connection: Connection,
    operation: str,
    file: str | PathLike | TextIO,
    parameters: Any,
    *,
    delimiter: str,
    text_format: TextFormat,
    encoding: str,
    hold: bool,
    batch_size: int,
    on_batch: Callable[[int], object] | None,
) -> int:
    _check_options(delimiter, batch_size)
    with connection.cursor(row_factory=_plain_row) as cursor:
        cursor.execute(operation, parameters, hold=hold)
        if cursor.description is None:
            raise ProgrammingError("the statement returned no result set")
        formatters = [column_text(c, text_format, connection.encoding)[0] for c in cursor._columns]
        rows = 0
        # Opened only now: a statement that fails leaves an existing file alone.
        with _open(file, "w", encoding) as output:
            for values in cursor:
                fields = [
                    "" if value is None else _escape(formatter(value), delimiter)
                    for formatter, value in zip(formatters, values, strict=True)
                ]
                try:
                    output.write(delimiter.join(fields) + delimiter + "\n")
                except UnicodeEncodeError as exc:
                    raise DataError(
                        f"row {rows + 1} has characters that cannot be written as {exc.encoding}"
                    ) from exc
                rows += 1
                if on_batch is not None and rows % batch_size == 0:
                    output.flush()
                    on_batch(rows)
            output.flush()
    return rows


# --------------------------------------------------------------------------- LOAD


def _load_error(
    error: Exception, row: int = 0, column: str | None = None, text: str | None = None
) -> LoadError:
    """``error`` as a load error, at ``row`` if it is about one record."""
    sqlcode = isamcode = 0
    message = str(error)
    unusable = False
    sqlstate = None
    if isinstance(error, Error):
        sqlcode, isamcode, sqlstate = error.sqlcode, error.isamcode, error.sqlstate
        message, unusable = error.message, error.connection_unusable
    if _TABLE_LOCKED in (sqlcode, isamcode):
        row = 0
    where = f" at row {row}" if row else ""
    if column is not None:
        where += f", column '{column}'"
    found = LoadError(f"Load failed{where}: {message}", sqlcode, isamcode, None, sqlstate, unusable)
    found.row, found.column, found.text = row, column, text
    return found


def load(
    connection: Connection,
    table: str,
    file: str | PathLike | TextIO,
    columns: Sequence[str] | None,
    *,
    delimiter: str,
    text_format: TextFormat,
    encoding: str,
    batch_size: int,
    on_batch: Callable[[int], object] | None,
) -> int:
    _check_options(delimiter, batch_size)
    if not table.strip():
        raise ProgrammingError("the table name is empty")
    if columns is not None and (isinstance(columns, str) or not columns):
        raise ProgrammingError("columns must be a list with at least one column name")
    with (
        _open(file, "r", encoding) as source,
        connection.cursor(row_factory=_plain_row) as cursor,
    ):
        names = "*" if columns is None else ", ".join(columns)
        try:
            cursor.execute(f"select {names} from {table} where 1 = 0")
        except Error as exc:
            raise _load_error(exc) from exc
        target = [(c.name, column_text(c, text_format, connection.encoding)[1]) for c in cursor._columns]
        into = table if columns is None else f"{table} ({names})"
        sql = f"insert into {into} values ({', '.join('?' * len(target))})"

        database_encoding = connection.encoding
        row = 0  # records read
        sent = 0  # records the server has accepted
        pending: list[list[BindValue]] = []

        def flush() -> None:
            nonlocal sent
            if not pending:
                return
            try:
                cursor._run_rows(sql, pending)
            except Error as exc:
                failed = 0 if exc.row_index is None else sent + exc.row_index + 1
                raise _load_error(exc, failed) from exc
            sent += len(pending)
            pending.clear()

        records = read_records(source, delimiter)
        while True:
            # A bad record is reported once everything before it is on the server, so that
            # LoadError.row means the same whichever side found the error.
            try:
                record = next(records, None)
            except UnicodeDecodeError as exc:
                flush()
                error = DataError(f"the file is not valid {exc.encoding}; give its encoding")
                raise _load_error(error) from exc
            if record is None:
                break
            row += 1
            if len(record) != len(target):
                flush()
                error = DataError(f"the record has {len(record)} field(s), {len(target)} expected")
                raise _load_error(error, row)
            binds = []
            for text, (name, parse) in zip(record, target, strict=True):
                try:
                    binds.append(NULL if text is None else encode_value(parse(text), database_encoding))
                except (DataError, ValueError) as exc:
                    flush()
                    raise _load_error(exc, row, name, text) from exc
            pending.append(binds)
            full_batch = on_batch is not None and row % batch_size == 0
            if full_batch or len(pending) >= _CHUNK_ROWS:
                flush()
            if full_batch:
                assert on_batch is not None
                on_batch(row)
        flush()
    return row
