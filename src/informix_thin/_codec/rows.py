"""Decoding of row images (SQ_TUPLE).

A *plan* is built once per statement from its description: one tuple
``(kind, start, width, arg, name)`` per column. ``decode_tuples`` then turns every complete
SQ_TUPLE message found in the receive buffer into a row, in one call.
"""

from __future__ import annotations

import struct
from datetime import date

from ..errors import DataError, NotSupportedError, ProtocolError
from .bson import bson_to_json
from .packed import decode_datetime, decode_decimal, decode_interval

K_INT = 0
K_CHAR = 1
K_VARCHAR = 2
K_SMALLINT = 3
K_DECIMAL = 4
K_DATE = 5
K_DATETIME = 6
K_BIGINT = 7
K_INT8 = 8
K_FLOAT = 9
K_SMFLOAT = 10
K_INTERVAL = 11
K_LVARCHAR = 12
K_BOOL = 13
K_BSON = 14
K_OPAQUE = 15
K_COMPLEX = 16
K_BYTE = 17
K_TEXT = 18
K_CLOB = 19
K_BLOB = 20
K_RAW = 21

_TUPLE_MESSAGE = 14

_SHORT = struct.Struct(">h")
_INT = struct.Struct(">i")
_LONG = struct.Struct(">q")
_REAL = struct.Struct(">f")
_DOUBLE = struct.Struct(">d")
_INT8 = struct.Struct(">hII")

_unpack_short = _SHORT.unpack_from
_unpack_int = _INT.unpack_from
_unpack_long = _LONG.unpack_from
_unpack_real = _REAL.unpack_from
_unpack_double = _DOUBLE.unpack_from
_unpack_int8 = _INT8.unpack_from

_DATE_BASE = date(1899, 12, 31).toordinal()

#: True when this file runs as a compiled extension.
_COMPILED = not __file__.endswith(".py")


class LobRef:
    """A large object that still has to be fetched: ``kind`` is one of the K_ constants
    and ``data`` the descriptor (BYTE/TEXT) or locator (CLOB/BLOB)."""

    __slots__ = ("kind", "data")

    def __init__(self, kind: int, data: bytes) -> None:
        self.kind = kind
        self.data = data


def decode_row(data: bytes, plan: list, walk: bool, encoding: str, trim: bool, varlen: bool) -> list:
    """Decode one row image into a list of values.

    Compiled, ``p`` is a C pointer into ``data`` and the numbers are assembled from bytes
    (rows.pxd holds the C types); interpreted, ``struct`` is faster. The column kinds are
    written as numbers, named in the K_ constants above, so that C compares integers.
    """
    p = data
    size = len(data)
    pos = 0
    row: list = []
    append = row.append
    name = ""
    latin = encoding == "iso8859-1"  # the usual code set has a faster decoder
    try:
        for kind, start, width, arg, name in plan:
            if walk:
                if kind == 2:  # VARCHAR
                    length = (1 + p[pos] if pos < size else 1) if varlen else width
                elif 12 <= kind <= 15 or kind == 19 or kind == 20:  # [flag][int32 length][data]
                    length = 5 + (_unpack_int(data, pos + 1)[0] if size - pos >= 5 else 0)
                elif kind == 16:  # ROW and collections: [int32 length][data]
                    length = 4 + (_unpack_int(data, pos)[0] if size - pos >= 4 else 0)
                else:
                    length = width
                off = pos
                pos += length
            else:
                off = start
                length = width
            if length < 0 or off < 0 or off + length > size:
                raise ProtocolError(f"column '{name}' does not fit in the row", -408)

            if kind == 0:  # INT, SERIAL
                if _COMPILED and length >= 4:
                    number = ((p[off] ^ 0x80) - 0x80) * 0x1000000 + p[off + 1] * 0x10000
                    number += p[off + 2] * 0x100 + p[off + 3]
                else:
                    number = _unpack_int(data, off)[0]
                append(None if number == -2147483648 else number)
            elif kind == 1:  # CHAR
                if p[off] == 0:
                    append(None)
                else:
                    end = off + length
                    while end > off and p[end - 1] == 0:
                        end -= 1
                    if trim:
                        while end > off and p[end - 1] == 32:
                            end -= 1
                    append(data[off:end].decode("latin-1") if latin else data[off:end].decode(encoding))
            elif kind == 2:  # VARCHAR
                count = p[off]
                if count > length - 1:
                    count = length - 1
                if count == 1 and p[off + 1] == 0:
                    append(None)
                else:
                    end = off + 1 + count
                    while end > off + 1 and p[end - 1] == 0:
                        end -= 1
                    start = off + 1
                    append(data[start:end].decode("latin-1") if latin else data[start:end].decode(encoding))
            elif kind == 3:  # SMALLINT
                if _COMPILED and length >= 2:
                    number = ((p[off] ^ 0x80) - 0x80) * 0x100 + p[off + 1]
                else:
                    number = _unpack_short(data, off)[0]
                append(None if number == -32768 else number)
            elif kind == 4:  # DECIMAL, MONEY
                append(decode_decimal(data[off : off + length], arg))
            elif kind == 5:  # DATE
                if _COMPILED and length >= 4:
                    number = ((p[off] ^ 0x80) - 0x80) * 0x1000000 + p[off + 1] * 0x10000
                    number += p[off + 2] * 0x100 + p[off + 3]
                else:
                    number = _unpack_int(data, off)[0]
                append(None if number == -2147483648 else date.fromordinal(_DATE_BASE + number))
            elif kind == 6:  # DATETIME
                append(decode_datetime(data[off : off + length], arg))
            elif kind == 7:  # BIGINT
                value = _unpack_long(data, off)[0]
                append(None if value == -9223372036854775808 else value)
            elif kind == 8:  # INT8
                sign, low, high = _unpack_int8(data, off)
                value = (high << 32) | low
                append(None if sign == 0 else -value if sign < 0 else value)
            elif kind == 9:  # FLOAT
                append(None if data[off : off + 8] == b"\xff" * 8 else _unpack_double(data, off)[0])
            elif kind == 10:  # SMALLFLOAT
                append(None if data[off : off + 4] == b"\xff" * 4 else _unpack_real(data, off)[0])
            elif kind == 11:  # INTERVAL
                append(decode_interval(data[off : off + length], arg))
            elif kind == 12:  # LVARCHAR, JSON
                if p[off] == 1:
                    append(None)
                else:
                    append(data[off + 5 : off + length].rstrip(b"\x00").decode(encoding))
            elif kind == 13:  # BOOLEAN
                append(None if p[off] == 1 else length > 5 and p[off + 5] != 0)
            elif kind == 14:  # BSON
                if p[off] == 1 or length <= 5:
                    append(None)
                else:
                    append(bson_to_json(data[off + 5 : off + length]))
            elif kind == 15:  # other opaque types
                append(None if p[off] == 1 else data[off + 5 : off + length])
            elif kind == 17 or kind == 18:  # BYTE, TEXT
                # tb_flags & 1 marks NULL; asking the server for such a value fails.
                if length < 40:
                    raise ProtocolError(f"column '{name}' has a short descriptor", -408)
                append(None if p[off + 39] & 1 else LobRef(kind, data[off : off + length]))
            elif kind == 19 or kind == 20:  # CLOB, BLOB
                append(None if p[off] == 1 else LobRef(kind, data[off + 5 : off + length]))
            elif kind == 16:
                raise NotSupportedError(
                    f"column '{name}' is a ROW or collection, which is not supported yet; "
                    f"select it as {name}::lvarchar"
                )
            else:
                append(data[off : off + length])
        if walk and pos != size:
            raise ProtocolError(f"{size - pos} byte(s) are left after the last column", -408)
    except UnicodeDecodeError as exc:
        raise DataError(
            f"column '{name}' holds bytes that are not valid {encoding}: {exc.object[:40]!r}"
        ) from exc
    except (ValueError, OverflowError) as exc:
        raise DataError(f"column '{name}' holds a value Python cannot represent: {exc}") from exc
    except (IndexError, struct.error) as exc:
        raise ProtocolError(f"column '{name}' does not fit in the row", -408) from exc
    return row


def decode_tuples(
    buf: bytearray,
    pos: int,
    plan: list,
    walk: bool,
    encoding: str,
    trim: bool,
    varlen: bool,
    large: bool,
    rows: list,
    errors: list,
) -> int:
    """Decode the complete SQ_TUPLE messages starting at ``pos`` (the message code).

    Returns the position after the last one. A row that cannot be converted is reported
    in ``errors`` and reading goes on, so the reply is consumed to its end.
    """
    head_size = 8 if large else 6
    # One copy of what is unread; the rows are slices of it.
    data = bytes(memoryview(buf)[pos:])
    p = data
    end = len(data)
    here = 0
    while end - here >= head_size:
        if p[here] != 0 or p[here + 1] != _TUPLE_MESSAGE:
            break
        if large:
            size = _unpack_int(data, here + 4)[0]
        else:
            size = _unpack_short(data, here + 4)[0]
        if size < 0:
            raise ProtocolError("negative row size", -408)
        start = here + head_size
        stop = start + size + (size & 1)
        if stop > end:
            break
        here = stop
        if size == 0 or errors:
            continue
        try:
            rows.append(decode_row(data[start : start + size], plan, walk, encoding, trim, varlen))
        except (DataError, NotSupportedError) as exc:
            errors.append(exc)
    return pos + here
