"""informix_thin: a DB-API 2.0 driver for IBM Informix over the native SQLI protocol.

    import informix_thin

    with informix_thin.connect("dbhost", 9088, server="ol_informix1210",
                               user="me", password="...", database="stores") as conn:
        with conn.cursor() as cursor:
            cursor.execute("select fname from customer where customer_num = ?", (101,))
            print(cursor.fetchone())
        conn.commit()

Leaving the ``with`` block closes the connection and rolls back what was not committed.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError as _PackageNotFoundError
from importlib.metadata import version as _version

from ._codec import implementation as __impl__  # "python" or "cython"
from ._text import TextFormat
from .connection import Connection, connect
from .cursor import Column, Cursor, dict_row, namedtuple_row
from .errors import (
    DatabaseError,
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    InternalError,
    LoadError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
    ProtocolError,
    QueryTimeoutError,
    Warning,
)
from .pool import ConnectionPool, PoolTimeoutError
from .types import (
    BINARY,
    DATETIME,
    NUMBER,
    ROWID,
    STRING,
    Binary,
    Blob,
    Bson,
    Byte,
    Clob,
    Date,
    DateFromTicks,
    IfxDateTime,
    IntervalYM,
    Json,
    LVarchar,
    SqlType,
    Text,
    Time,
    TimeFromTicks,
    Timestamp,
    TimestampFromTicks,
    TimeUnit,
)

try:
    __version__ = _version("informix-thin")
except _PackageNotFoundError:  # run from a source tree that was not installed
    __version__ = "0+unknown"

apilevel = "2.0"
threadsafety = 1  # threads may share the module, not a connection
paramstyle = "qmark"  # ':name' also works when the parameters are a mapping

__all__ = [
    "__impl__",
    "connect",
    "Connection",
    "Cursor",
    "Column",
    "ConnectionPool",
    "PoolTimeoutError",
    "dict_row",
    "namedtuple_row",
    "Warning",
    "Error",
    "InterfaceError",
    "DatabaseError",
    "DataError",
    "OperationalError",
    "IntegrityError",
    "InternalError",
    "ProgrammingError",
    "NotSupportedError",
    "ProtocolError",
    "QueryTimeoutError",
    "LoadError",
    "Binary",
    "Date",
    "Time",
    "Timestamp",
    "DateFromTicks",
    "TimeFromTicks",
    "TimestampFromTicks",
    "STRING",
    "BINARY",
    "NUMBER",
    "DATETIME",
    "ROWID",
    "SqlType",
    "TimeUnit",
    "IntervalYM",
    "IfxDateTime",
    "Text",
    "Byte",
    "Clob",
    "Blob",
    "Json",
    "Bson",
    "LVarchar",
    "TextFormat",
    "apilevel",
    "threadsafety",
    "paramstyle",
]
