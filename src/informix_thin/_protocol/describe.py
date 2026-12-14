"""SQ_DESCRIBE: the description of a prepared statement and the decoding plan for its rows."""

from __future__ import annotations

from dataclasses import dataclass, field

from .._codec import rows as codec_rows
from .._codec.packed import packed_size
from ..types import SqlType
from .capabilities import Capabilities
from .stream import Proto, Stream

# Extended type ids of built-in opaque types.
_XID_LVARCHAR = 1
_XID_BOOLEAN = 5
_XID_BLOB = 10
_XID_CLOB = 11
_XID_LONGLVARCHAR = 24
_XID_JSON = 25
_XID_BSON = 26

_FLAG_NOT_NULL = 0x100
_FLAG_DISTINCT = 0x800

_OPAQUE = (SqlType.UDTVAR, SqlType.UDTFIXED)
_COMPLEX = (SqlType.SET, SqlType.MULTISET, SqlType.LIST, SqlType.ROW, SqlType.COLLECTION)
_PACKED = (SqlType.DECIMAL, SqlType.MONEY, SqlType.DATETIME, SqlType.INTERVAL)


@dataclass(slots=True)
class Column:
    name: str
    type: int  #: SqlType code after the built-in opaque types are told apart
    type_word: int
    length: int
    extended_id: int = 0
    owner: str = ""
    type_name: str = ""
    source_type: int = 0
    start: int = 0

    @property
    def nullable(self) -> bool:
        return not self.type_word & _FLAG_NOT_NULL

    @property
    def distinct(self) -> bool:
        return bool(self.type_word & _FLAG_DISTINCT)


@dataclass(slots=True)
class Statement:
    id: int
    type: int
    tuple_size: int
    columns: list[Column] = field(default_factory=list)
    walk: bool = False  #: rows hold variable-width fields
    unsupported: str | None = None
    plan: list = field(default_factory=list)
    sql: str = ""
    param_count: int = 0

    @property
    def returns_rows(self) -> bool:
        return self.type == 2 or (self.type == 56 and bool(self.columns))


def _effective_type(base: int, extended_id: int) -> int:
    if base == SqlType.LVARCHAR:
        return SqlType.LVARCHAR
    if base in _OPAQUE:
        return {
            _XID_LVARCHAR: SqlType.LVARCHAR,
            _XID_LONGLVARCHAR: SqlType.LVARCHAR,
            _XID_CLOB: SqlType.CLOB,
            _XID_BLOB: SqlType.BLOB,
            _XID_JSON: SqlType.JSON,
            _XID_BSON: SqlType.BSON,
            _XID_BOOLEAN: SqlType.BOOLEAN,
        }.get(extended_id, base)
    return base


def _plan_entry(column: Column, caps: Capabilities) -> tuple:
    """``(kind, start, width, arg, name)`` for one column."""
    kind_of = {
        SqlType.CHAR: codec_rows.K_CHAR,
        SqlType.NCHAR: codec_rows.K_CHAR,
        SqlType.VARCHAR: codec_rows.K_VARCHAR,
        SqlType.NVARCHAR: codec_rows.K_VARCHAR,
        SqlType.SMALLINT: codec_rows.K_SMALLINT,
        SqlType.INT: codec_rows.K_INT,
        SqlType.SERIAL: codec_rows.K_INT,
        SqlType.BIGINT: codec_rows.K_BIGINT,
        SqlType.BIGSERIAL: codec_rows.K_BIGINT,
        SqlType.INT8: codec_rows.K_INT8,
        SqlType.SERIAL8: codec_rows.K_INT8,
        SqlType.FLOAT: codec_rows.K_FLOAT,
        SqlType.SMALLFLOAT: codec_rows.K_SMFLOAT,
        SqlType.DECIMAL: codec_rows.K_DECIMAL,
        SqlType.MONEY: codec_rows.K_DECIMAL,
        SqlType.DATE: codec_rows.K_DATE,
        SqlType.DATETIME: codec_rows.K_DATETIME,
        SqlType.INTERVAL: codec_rows.K_INTERVAL,
        SqlType.LVARCHAR: codec_rows.K_LVARCHAR,
        SqlType.JSON: codec_rows.K_LVARCHAR,
        SqlType.BSON: codec_rows.K_BSON,
        SqlType.BOOLEAN: codec_rows.K_BOOL,
        SqlType.UDTVAR: codec_rows.K_OPAQUE,
        SqlType.UDTFIXED: codec_rows.K_OPAQUE,
        SqlType.BYTE: codec_rows.K_BYTE,
        SqlType.TEXT: codec_rows.K_TEXT,
        SqlType.CLOB: codec_rows.K_CLOB,
        SqlType.BLOB: codec_rows.K_BLOB,
    }
    kind = kind_of.get(column.type)
    if kind is None:
        kind = codec_rows.K_COMPLEX if column.type in _COMPLEX else codec_rows.K_RAW
    width = column.length
    arg = 0
    if column.type in _PACKED:
        width = packed_size(column.length)
        arg = column.length & 0xFFFF
        if column.type in (SqlType.DECIMAL, SqlType.MONEY):
            arg = column.length & 0xFF  # the scale
    elif column.type in (SqlType.VARCHAR, SqlType.NVARCHAR):
        width = column.length + 1
    elif column.type in (SqlType.BYTE, SqlType.TEXT):
        width = 68 if caps.long_rowid else 56
    elif column.type == SqlType.BOOLEAN:
        width = 6
    return (kind, column.start, width, arg, column.name)


def build_statement(
    statement_type: int, statement_id: int, tuple_size: int, columns: list[Column], caps: Capabilities
) -> Statement:
    statement = Statement(statement_id, statement_type, tuple_size, columns)
    for column in columns:
        base = column.type_word & 0xFF
        if (
            (column.type >= SqlType.LVARCHAR and column.type not in (SqlType.BIGINT, SqlType.BIGSERIAL))
            or base in _OPAQUE
            or column.type in _COMPLEX
        ):
            statement.walk = True
        elif column.type in (SqlType.VARCHAR, SqlType.NVARCHAR):
            statement.walk = statement.walk or caps.varchar_varlen
        elif column.type > SqlType.SERIAL8 and column.type not in (SqlType.BIGINT, SqlType.BIGSERIAL):
            statement.unsupported = f"column '{column.name}' has the unsupported type {column.type}"
    statement.plan = [_plan_entry(column, caps) for column in columns]
    return statement


def read_describe(stream: Stream, caps: Capabilities) -> Proto[Statement]:
    statement_type = yield from stream.int16()
    statement_id = yield from stream.int16()
    yield from stream.int32()  # estimated cost
    tuple_size = yield from (stream.int32() if caps.large_tuple else stream.int16())
    count = yield from stream.int16()
    table_size = yield from (stream.int32() if caps.offset32 else stream.int16())

    columns = []
    for _ in range(count):
        yield from (stream.int32() if caps.offset32 else stream.int16())  # field index
        start = yield from (stream.int32() if caps.extended_descriptor else stream.int16())
        type_word = yield from stream.int16()
        extended_id = source_type = 0
        owner = type_name = ""
        if caps.extended_descriptor:
            extended_id = yield from stream.int32()
            owner = yield from stream.char()
            type_name = yield from stream.char()
            yield from stream.read(4)  # reference, alignment
            source_type = yield from stream.int32()
            length = yield from stream.int32()
        else:
            length = yield from stream.int16()
        columns.append(
            Column(
                "",
                _effective_type(type_word & 0xFF, extended_id),
                type_word & 0xFFFF,
                length,
                extended_id,
                owner,
                type_name,
                source_type,
                start,
            )
        )

    if table_size > 0:
        table = yield from stream.padded(table_size)
        names = [n for n in table.decode(stream.encoding, "replace").split("\x00") if n]
        for column, name in zip(columns, names, strict=False):
            column.name = name

    return build_statement(statement_type, statement_id, tuple_size, columns, caps)
