"""BSON to JSON text and back, using the MongoDB Extended JSON wrappers for values that
plain JSON cannot hold (``$oid``, ``$date``, ``$binary``, ``$numberLong`` ...)."""

from __future__ import annotations

import base64
import json
import struct
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

_INT32 = struct.Struct("<i")
_UINT32 = struct.Struct("<I")
_INT64 = struct.Struct("<q")
_DOUBLE = struct.Struct("<d")

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _cstring(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(0, pos)
    return data[pos:end].decode("utf-8"), end + 1


def _document(data: bytes, pos: int, as_array: bool) -> tuple[Any, int]:
    end = pos + _INT32.unpack_from(data, pos)[0]
    pos += 4
    keys: list[str] = []
    values: list[Any] = []
    while True:
        kind = data[pos]
        pos += 1
        if kind == 0:
            break
        key, pos = _cstring(data, pos)
        value, pos = _value(data, pos, kind)
        keys.append(key)
        values.append(value)
    if pos != end:
        raise ValueError("malformed BSON document")
    return (values if as_array else dict(zip(keys, values, strict=True))), pos


def _value(data: bytes, pos: int, kind: int) -> tuple[Any, int]:
    if kind == 0x01:
        return _DOUBLE.unpack_from(data, pos)[0], pos + 8
    if kind == 0x02:
        size = _INT32.unpack_from(data, pos)[0]
        pos += 4
        return data[pos : pos + size - 1].decode("utf-8"), pos + size
    if kind in (0x03, 0x04):
        return _document(data, pos, kind == 0x04)
    if kind == 0x05:
        size = _INT32.unpack_from(data, pos)[0]
        subtype = data[pos + 4]
        pos += 5
        encoded = base64.b64encode(data[pos : pos + size]).decode("ascii")
        return {"$binary": {"base64": encoded, "subType": f"{subtype:02x}"}}, pos + size
    if kind == 0x07:
        return {"$oid": data[pos : pos + 12].hex()}, pos + 12
    if kind == 0x08:
        return data[pos] != 0, pos + 1
    if kind == 0x09:
        millis = _INT64.unpack_from(data, pos)[0]
        moment = _EPOCH + timedelta(milliseconds=millis)
        text = moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
        return {"$date": text}, pos + 8
    if kind == 0x0A:
        return None, pos
    if kind == 0x0B:
        pattern, pos = _cstring(data, pos)
        options, pos = _cstring(data, pos)
        return {"$regularExpression": {"pattern": pattern, "options": options}}, pos
    if kind == 0x10:
        return _INT32.unpack_from(data, pos)[0], pos + 4
    if kind == 0x11:
        increment = _UINT32.unpack_from(data, pos)[0]
        seconds = _UINT32.unpack_from(data, pos + 4)[0]
        return {"$timestamp": {"t": seconds, "i": increment}}, pos + 8
    if kind == 0x12:
        return _INT64.unpack_from(data, pos)[0], pos + 8
    if kind == 0xFF:
        return {"$minKey": 1}, pos
    if kind == 0x7F:
        return {"$maxKey": 1}, pos
    raise ValueError(f"unsupported BSON element type 0x{kind:02X}")


def bson_to_json(data: bytes) -> str:
    document, _ = _document(bytes(data), 0, False)
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"))


def _cstring_bytes(name: str) -> bytes:
    encoded = name.encode("utf-8")
    if 0 in encoded:
        raise ValueError("a BSON key cannot contain a NUL character")
    return encoded + b"\x00"


def _wrap(body: bytes) -> bytes:
    return _INT32.pack(len(body) + 5) + body + b"\x00"


def _encode_wrapper(value: dict[str, Any]) -> tuple[int, bytes] | None:
    if len(value) != 1:
        return None
    ((key, inner),) = value.items()
    if key == "$oid":
        raw = bytes.fromhex(inner)
        if len(raw) != 12:
            raise ValueError("$oid must be 24 hex characters")
        return 0x07, raw
    if key == "$date":
        if isinstance(inner, str):
            moment = datetime.fromisoformat(inner.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            millis = (moment - _EPOCH) // timedelta(milliseconds=1)
        else:
            millis = int(inner["$numberLong"] if isinstance(inner, dict) else inner)
        return 0x09, _INT64.pack(millis)
    if key == "$binary":
        payload = base64.b64decode(inner["base64"])
        subtype = int(inner.get("subType", "00"), 16)
        return 0x05, _INT32.pack(len(payload)) + bytes((subtype,)) + payload
    if key == "$regularExpression":
        return 0x0B, _cstring_bytes(inner.get("pattern", "")) + _cstring_bytes(inner.get("options", ""))
    if key == "$timestamp":
        return 0x11, _UINT32.pack(inner.get("i", 0)) + _UINT32.pack(inner.get("t", 0))
    if key == "$numberLong":
        return 0x12, _INT64.pack(int(inner))
    if key == "$numberInt":
        return 0x10, _INT32.pack(int(inner))
    if key == "$numberDouble":
        return 0x01, _DOUBLE.pack(float(inner))
    if key == "$minKey":
        return 0xFF, b""
    if key == "$maxKey":
        return 0x7F, b""
    return None


def _encode(value: Any) -> tuple[int, bytes]:
    if value is None:
        return 0x0A, b""
    if isinstance(value, bool):
        return 0x08, b"\x01" if value else b"\x00"
    if isinstance(value, int):
        if -(2**31) <= value < 2**31:
            return 0x10, _INT32.pack(value)
        if -(2**63) <= value < 2**63:
            return 0x12, _INT64.pack(value)
        return 0x01, _DOUBLE.pack(float(value))
    if isinstance(value, (float, Decimal)):
        return 0x01, _DOUBLE.pack(float(value))
    if isinstance(value, str):
        encoded = value.encode("utf-8")
        return 0x02, _INT32.pack(len(encoded) + 1) + encoded + b"\x00"
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return 0x09, _INT64.pack((value - _EPOCH) // timedelta(milliseconds=1))
    if isinstance(value, (bytes, bytearray)):
        return 0x05, _INT32.pack(len(value)) + b"\x00" + bytes(value)
    if isinstance(value, dict):
        wrapper = _encode_wrapper(value)
        if wrapper is not None:
            return wrapper
        return 0x03, _encode_document(value.items())
    if isinstance(value, (list, tuple)):
        return 0x04, _encode_document((str(i), item) for i, item in enumerate(value))
    raise TypeError(f"cannot encode {type(value).__name__} as BSON")


def _encode_document(items) -> bytes:
    body = bytearray()
    for key, item in items:
        kind, payload = _encode(item)
        body.append(kind)
        body += _cstring_bytes(str(key))
        body += payload
    return _wrap(bytes(body))


def to_bson(value: Any) -> bytes:
    """Encode a ``dict`` (or JSON text holding an object) as a BSON document."""
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise ValueError("a BSON document must be a JSON object at the root")
    return _encode_document(value.items())
