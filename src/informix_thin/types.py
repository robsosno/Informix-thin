"""Python types for Informix values that have no exact standard library counterpart,
parameter wrappers, and the PEP 249 type objects."""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from typing import Any

__all__ = [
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
]


class SqlType:
    """Informix type codes as they appear in ``cursor.description``."""

    CHAR = 0
    SMALLINT = 1
    INT = 2
    FLOAT = 3
    SMALLFLOAT = 4
    DECIMAL = 5
    SERIAL = 6
    DATE = 7
    MONEY = 8
    NULL = 9
    DATETIME = 10
    BYTE = 11
    TEXT = 12
    VARCHAR = 13
    INTERVAL = 14
    NCHAR = 15
    NVARCHAR = 16
    INT8 = 17
    SERIAL8 = 18
    SET = 19
    MULTISET = 20
    LIST = 21
    ROW = 22
    COLLECTION = 23
    UDTVAR = 40
    UDTFIXED = 41
    LVARCHAR = 43
    SENDRECV = 44
    BOOLEAN = 45
    BIGINT = 52
    BIGSERIAL = 53
    # Used only by this driver, never sent to the server.
    CLOB = 101
    BLOB = 102
    JSON = 103
    BSON = 104

    NAMES = {
        0: "char",
        1: "smallint",
        2: "integer",
        3: "float",
        4: "smallfloat",
        5: "decimal",
        6: "serial",
        7: "date",
        8: "money",
        9: "null",
        10: "datetime",
        11: "byte",
        12: "text",
        13: "varchar",
        14: "interval",
        15: "nchar",
        16: "nvarchar",
        17: "int8",
        18: "serial8",
        19: "set",
        20: "multiset",
        21: "list",
        22: "row",
        23: "collection",
        40: "udtvar",
        41: "udtfixed",
        43: "lvarchar",
        44: "sendrecv",
        45: "boolean",
        52: "bigint",
        53: "bigserial",
        101: "clob",
        102: "blob",
        103: "json",
        104: "bson",
    }


class TimeUnit:
    """Field codes used in DATETIME and INTERVAL qualifiers."""

    YEAR = 0
    MONTH = 2
    DAY = 4
    HOUR = 6
    MINUTE = 8
    SECOND = 10
    FRACTION1 = 11
    FRACTION2 = 12
    FRACTION3 = 13
    FRACTION4 = 14
    FRACTION5 = 15


@dataclass(frozen=True, order=True)
class IntervalYM:
    """INTERVAL YEAR TO MONTH as a signed number of months."""

    months: int = 0

    @classmethod
    def of(cls, years: int = 0, months: int = 0) -> IntervalYM:
        return cls(years * 12 + months)

    @property
    def years(self) -> int:
        """Whole years, rounded toward zero."""
        return int(self.months / 12)

    @property
    def remaining_months(self) -> int:
        """Months left after the whole years, with the sign of the interval."""
        return self.months - self.years * 12

    def __neg__(self) -> IntervalYM:
        return IntervalYM(-self.months)

    def __str__(self) -> str:
        sign = "-" if self.months < 0 else ""
        years, months = divmod(abs(self.months), 12)
        return f"{sign}{years}-{months:02d}"


@dataclass(frozen=True)
class IfxDateTime:
    """A DATETIME value that does not start at YEAR, for example MONTH TO DAY.

    Fields outside ``first``..``last`` are ``None``; the driver never invents them.
    """

    first: int
    last: int
    year: int | None = None
    month: int | None = None
    day: int | None = None
    hour: int | None = None
    minute: int | None = None
    second: int | None = None
    microsecond: int | None = None

    def __str__(self) -> str:
        text = ""
        for value, separator, width in (
            (self.year, "", 4),
            (self.month, "-", 2),
            (self.day, "-", 2),
            (self.hour, " ", 2),
            (self.minute, ":", 2),
            (self.second, ":", 2),
        ):
            if value is not None:
                text += (separator if text else "") + f"{value:0{width}d}"
        if self.microsecond is not None:
            digits = max(1, self.last - 10)
            text += "." + f"{self.microsecond:06d}"[:digits]
        return text


@dataclass(frozen=True)
class Text:
    """Bind a value as TEXT (a simple large object)."""

    value: str | bytes


@dataclass(frozen=True)
class Byte:
    """Bind a value as BYTE (a simple large object). Plain ``bytes`` do this too."""

    value: bytes


@dataclass(frozen=True)
class Clob:
    """Bind a value as CLOB (a smart large object)."""

    value: str


@dataclass(frozen=True)
class Blob:
    """Bind a value as BLOB (a smart large object)."""

    value: bytes


@dataclass(frozen=True)
class LVarchar:
    """Bind a string as LVARCHAR."""

    value: str


@dataclass(frozen=True)
class Json:
    """Bind a value as JSON. A ``str`` is sent as it is, anything else is serialized."""

    value: Any


@dataclass(frozen=True)
class Bson:
    """Bind a value as BSON. ``bytes`` are sent as they are, anything else is encoded."""

    value: Any


class _TypeObject:
    """Compares equal to every type code of one PEP 249 group."""

    def __init__(self, name: str, *codes: int) -> None:
        self.name = name
        self.codes = frozenset(codes)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _TypeObject):
            return other is self
        if isinstance(other, int):
            return other in self.codes
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.name)

    def __repr__(self) -> str:
        return f"informix_thin.{self.name}"


STRING = _TypeObject(
    "STRING",
    SqlType.CHAR,
    SqlType.VARCHAR,
    SqlType.NCHAR,
    SqlType.NVARCHAR,
    SqlType.LVARCHAR,
    SqlType.TEXT,
    SqlType.CLOB,
    SqlType.JSON,
    SqlType.BSON,
)
BINARY = _TypeObject("BINARY", SqlType.BYTE, SqlType.BLOB, SqlType.UDTVAR, SqlType.UDTFIXED)
NUMBER = _TypeObject(
    "NUMBER",
    SqlType.SMALLINT,
    SqlType.INT,
    SqlType.FLOAT,
    SqlType.SMALLFLOAT,
    SqlType.DECIMAL,
    SqlType.SERIAL,
    SqlType.MONEY,
    SqlType.INT8,
    SqlType.SERIAL8,
    SqlType.BIGINT,
    SqlType.BIGSERIAL,
    SqlType.BOOLEAN,
)
DATETIME = _TypeObject("DATETIME", SqlType.DATE, SqlType.DATETIME, SqlType.INTERVAL)
ROWID = _TypeObject("ROWID")

Binary = bytes
Date = _dt.date
Time = _dt.time
Timestamp = _dt.datetime


def DateFromTicks(ticks: float) -> _dt.date:
    return _dt.date.fromtimestamp(ticks)


def TimeFromTicks(ticks: float) -> _dt.time:
    return _dt.datetime.fromtimestamp(ticks).time()


def TimestampFromTicks(ticks: float) -> _dt.datetime:
    return _dt.datetime.fromtimestamp(ticks)
