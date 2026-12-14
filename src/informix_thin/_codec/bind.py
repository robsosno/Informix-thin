"""Encoding of parameter values (SQ_BIND)."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any, NamedTuple

from ..errors import DataError, ProgrammingError
from ..types import Bson, Byte, IfxDateTime, IntervalYM, Json, LVarchar, SqlType, Text
from .bson import to_bson
from .packed import encode_datetime, encode_decimal, encode_interval
from .wire import Writer, pack_double, pack_int8, pack_int16, pack_int32

MAX_STRING = 32767

_DATE_BASE = dt.date(1899, 12, 31).toordinal()
_BLOB_CHUNK = 1024


class BindValue(NamedTuple):
    """One encoded parameter. ``data`` is ``None`` for NULL, ``blob`` is the payload of a
    BYTE/TEXT value that travels after the parameters."""

    type: int
    data: bytes | None
    precision: int = 0
    blob: bytes | None = None
    owner: str = ""
    name: str = ""


NULL = BindValue(SqlType.CHAR, None)


def _lob(kind: int, payload: bytes, long_row_id: bool) -> BindValue:
    width, size_at = (68, 32) if long_row_id else (56, 16)
    descriptor = bytearray(width)
    descriptor[size_at : size_at + 4] = pack_int32(len(payload))
    return BindValue(kind, bytes(descriptor), width, payload)


def opaque(name: str, payload: bytes, precision: int, owner: str = "") -> BindValue:
    """A user defined type sent in its SENDRECV form (JSON, BSON, a smart LOB locator)."""
    return BindValue(SqlType.SENDRECV, pack_int32(len(payload)) + payload, precision, None, owner, name)


def _text(value: str, encoding: str) -> bytes:
    try:
        return value.encode(encoding)
    except UnicodeEncodeError as exc:
        bad = value[exc.start : exc.end]
        raise DataError(f"{bad!r} cannot be written in the database code set {encoding}") from exc


def _as_base_type(value: Any) -> Any:
    """The value as an instance of the built-in type it derives from, or ``None``."""
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, bytes):
        return bytes(value)
    if isinstance(value, Decimal):
        return Decimal(value)
    if isinstance(value, dt.datetime):
        return dt.datetime.combine(value.date(), value.timetz())
    if isinstance(value, dt.date):
        return dt.date.fromordinal(value.toordinal())
    if isinstance(value, dt.time):
        return value.replace()
    if isinstance(value, dt.timedelta):
        return dt.timedelta(value.days, value.seconds, value.microseconds)
    return None


def encode_value(value: Any, encoding: str, long_row_id: bool = False) -> BindValue:
    """Encode one Python value. The Informix type follows from the Python type."""
    if value is None:
        return NULL
    cls = type(value)
    if cls is str:
        data = _text(value, encoding)
        if len(data) > MAX_STRING:
            return _lob(SqlType.TEXT, data, long_row_id)
        return BindValue(SqlType.CHAR, pack_int16(len(data)) + data)
    if cls is int:
        if -2147483648 < value <= 2147483647:
            return BindValue(SqlType.INT, pack_int32(value), 4)
        if -9223372036854775808 < value <= 9223372036854775807:
            return BindValue(SqlType.INT8, pack_int8(value), 10)
        return _decimal(Decimal(value))
    if cls is float:
        return BindValue(SqlType.FLOAT, pack_double(value), 8)
    if cls is bool:
        return encode_value("t" if value else "f", encoding)
    if cls is Decimal:
        return _decimal(value)
    if cls is dt.date:
        return BindValue(SqlType.DATE, pack_int32(value.toordinal() - _DATE_BASE), 4)
    if cls is dt.datetime or cls is dt.time:
        if value.tzinfo is not None:
            raise DataError(
                "Informix date and time types have no time zone; convert the value and drop tzinfo"
            )
        data, qual = encode_datetime(value)
        return BindValue(SqlType.DATETIME, data, qual)
    if cls is dt.timedelta or cls is IntervalYM:
        try:
            data, qual = encode_interval(value)
        except ValueError as exc:
            raise DataError(str(exc)) from exc
        return BindValue(SqlType.INTERVAL, data, qual)
    if cls is bytes or cls is bytearray or cls is memoryview:
        return _lob(SqlType.BYTE, bytes(value), long_row_id)
    if cls is BindValue:
        return value
    if cls is IfxDateTime:
        try:
            data, qual = encode_datetime(value)
        except ValueError as exc:
            raise DataError(str(exc)) from exc
        return BindValue(SqlType.DATETIME, data, qual)
    if cls is Text:
        payload = value.value
        if payload is None:
            return BindValue(SqlType.TEXT, None)
        if isinstance(payload, str):
            payload = _text(payload, encoding)
        return _lob(SqlType.TEXT, bytes(payload), long_row_id)
    if cls is Byte:
        if value.value is None:
            return BindValue(SqlType.BYTE, None)
        return _lob(SqlType.BYTE, bytes(value.value), long_row_id)
    if cls is LVarchar:
        if value.value is None:
            return BindValue(SqlType.LVARCHAR, None, name="lvarchar")
        data = _text(value.value, encoding)
        if len(data) > MAX_STRING:
            raise DataError("an LVARCHAR parameter is limited to 32767 bytes")
        return BindValue(SqlType.LVARCHAR, pack_int32(len(data)) + data, len(data), name="lvarchar")
    if cls is Json:
        if value.value is None:
            return BindValue(SqlType.SENDRECV, None, owner="informix", name="json")
        text = value.value if isinstance(value.value, str) else json.dumps(value.value, ensure_ascii=False)
        data = _text(text, encoding)
        return opaque("json", data, min(len(data), MAX_STRING), "informix")
    if cls is Bson:
        if value.value is None:
            return BindValue(SqlType.SENDRECV, None, owner="informix", name="bson")
        try:
            data = bytes(value.value) if isinstance(value.value, (bytes, bytearray)) else to_bson(value.value)
        except (TypeError, ValueError) as exc:
            raise DataError(f"cannot encode the value as BSON: {exc}") from exc
        return opaque("bson", data, min(len(data), MAX_STRING), "informix")
    # Subclasses (enums, str subclasses ...) are sent as their base type.
    plain = _as_base_type(value)
    if plain is not None:
        return encode_value(plain, encoding, long_row_id)
    if cls.__name__ == "UUID":
        return encode_value(str(value), encoding)
    raise ProgrammingError(f"a value of type {cls.__name__} cannot be used as a query parameter")


def _decimal(value: Decimal) -> BindValue:
    try:
        data, scale = encode_decimal(value)
    except ValueError as exc:
        raise DataError(str(exc)) from exc
    return BindValue(SqlType.DECIMAL, data, scale)


def write_bind(writer: Writer, values: list[BindValue]) -> None:
    """Append SQ_BIND (and SQ_BBIND with the BYTE/TEXT payloads) to a request."""
    writer.int16(5)  # SQ_BIND
    writer.int16(len(values))
    blobs: list[bytes] = []
    for kind, data, precision, blob, owner, name in values:
        writer.int16(kind)
        # An extended type names itself before the indicator, so a NULL still has a type.
        if kind > 18 and kind != SqlType.BIGINT and kind != SqlType.BIGSERIAL:
            writer.char(owner)
            writer.char(name)
        if data is None:
            writer.int16(-1)
            writer.int16(0)
            continue
        writer.int16(0)
        writer.int16(precision)
        writer.padded(data)
        if blob is not None:
            blobs.append(blob)
    if blobs:
        writer.int16(41)  # SQ_BBIND
        writer.int16(len(blobs))
        for blob in blobs:
            for start in range(0, len(blob), _BLOB_CHUNK):
                chunk = blob[start : start + _BLOB_CHUNK]
                writer.int16(39)  # SQ_BLOB
                writer.int16(len(chunk))
                writer.padded(chunk)
            writer.int16(39)
            writer.int16(0)
