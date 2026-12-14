"""The codec against byte images produced by Informix.Data (tests/fixtures/values.json).

Regenerating them needs the .NET sources: see the header of tools/fixtures/Program.cs.
"""

from __future__ import annotations

import datetime as dt
import json
import pickle
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

import informix_thin as ifx
from informix_thin import _codec
from informix_thin._codec import bind, bson, codeset, packed, rows, wire

CASES = json.loads((Path(__file__).parent / "fixtures" / "values.json").read_text(encoding="utf-8"))


def _cases(kind: str) -> list[dict]:
    found = [case for case in CASES if case["kind"] == kind]
    assert found, kind
    return found


def _one(kind: int, data: bytes, width: int | None = None, arg: int = 0):
    plan = [(kind, 0, len(data) if width is None else width, arg, "c")]
    return rows.decode_row(data, plan, False, "iso8859-1", False, True)[0]


@pytest.mark.parametrize(
    "kind,row_kind,null",
    [
        ("smallint", rows.K_SMALLINT, -32768),
        ("integer", rows.K_INT, -2147483648),
        ("bigint", rows.K_BIGINT, -9223372036854775808),
    ],
)
def test_integers(kind, row_kind, null):
    for case in _cases(kind):
        data = bytes.fromhex(case["wire"])
        value = case["value"]
        assert _one(row_kind, data) == (None if value == null else value)
        if value != null:
            if kind == "bigint":
                assert wire.pack_int64(value) == data
            else:
                pack = wire.pack_int16 if kind == "smallint" else wire.pack_int32
                assert pack(value) == data


def test_int8():
    for case in _cases("int8"):
        data = bytes.fromhex(case["wire"])
        assert wire.pack_int8(case["value"]) == data
        assert _one(rows.K_INT8, data) == case["value"]
    assert _one(rows.K_INT8, bytes(10)) is None


def test_floats():
    for case in _cases("float"):
        data = bytes.fromhex(case["wire"])
        assert wire.pack_double(float(case["value"])) == data
        assert _one(rows.K_FLOAT, data) == float(case["value"])
    for case in _cases("smallfloat"):
        data = bytes.fromhex(case["wire"])
        assert wire.pack_real(float(case["value"])) == data
        assert _one(rows.K_SMFLOAT, data) == float(case["value"])
    assert _one(rows.K_FLOAT, b"\xff" * 8) is None
    assert _one(rows.K_SMFLOAT, b"\xff" * 4) is None


def test_dates():
    for case in _cases("date"):
        data = bytes.fromhex(case["wire"])
        value = dt.date.fromisoformat(case["value"])
        assert bind.encode_value(value, "iso8859-1").data == data
        assert _one(rows.K_DATE, data) == value
    assert _one(rows.K_DATE, bytes.fromhex("80000000")) is None


def test_decimals():
    for case in _cases("decimal"):
        data = bytes.fromhex(case["wire"])
        value = Decimal(case["value"])
        encoded, scale = packed.encode_decimal(value)
        assert (encoded, scale) == (data, case["qualifier"]), case["value"]
        decoded = packed.decode_decimal(data[2:], case["qualifier"])
        assert decoded == value and decoded.as_tuple().exponent == -case["qualifier"], case["value"]
    assert packed.decode_decimal(b"\x00\x00") is None
    assert packed.decode_decimal(b"") is None


def test_decimal_ignores_the_decimal_context():
    value = Decimal("12345678901234567890123456789012")
    with localcontext() as context:
        context.prec = 5
        encoded, _ = packed.encode_decimal(value)
        assert packed.decode_decimal(encoded[2:]) == value


def test_decimal_limits():
    for bad in ("NaN", "Infinity", "1E+200", "1E-200"):
        with pytest.raises(ifx.DataError):
            bind.encode_value(Decimal(bad), "iso8859-1")
    encoded, _ = packed.encode_decimal(Decimal("1." + "9" * 40))
    assert packed.decode_decimal(encoded[2:]) == 2


def test_datetimes():
    for case in _cases("datetime"):
        data = bytes.fromhex(case["wire"])
        qual = case["qualifier"]
        moment = dt.datetime.fromisoformat(case["value"])
        encoded, _ = packed.encode_datetime(moment, qual)
        assert encoded == data, (case["value"], packed.qualifier_name(qual))

        first, last = packed.first_field(qual), packed.last_field(qual)
        microsecond = 0
        if last > 10:
            step = 10 ** (6 - (last - 10))
            microsecond = moment.microsecond // step * step
        parts = {
            0: moment.year,
            2: moment.month,
            4: moment.day,
            6: moment.hour,
            8: moment.minute,
            10: moment.second,
        }
        names = {0: "year", 2: "month", 4: "day", 6: "hour", 8: "minute", 10: "second"}
        kept = {names[c]: v for c, v in parts.items() if first <= c <= last}
        expected: object
        if first >= 6:
            expected = dt.time(kept.get("hour", 0), kept.get("minute", 0), kept.get("second", 0), microsecond)
        elif first == 0 and last == 4:
            expected = moment.date()
        elif first == 0 and last >= 4:
            expected = dt.datetime(microsecond=microsecond, **kept)
        else:
            expected = ifx.IfxDateTime(first, last, microsecond=microsecond if last > 10 else None, **kept)
        assert packed.decode_datetime(data[2:], qual) == expected, packed.qualifier_name(qual)


def test_day_time_intervals():
    for case in _cases("interval_df"):
        data = bytes.fromhex(case["wire"])
        seconds, micros = case["value"]
        value = dt.timedelta(seconds=seconds, microseconds=micros)
        assert packed.encode_interval(value) == (data, case["qualifier"]), case["value"]
        assert packed.decode_interval(data[2:], case["qualifier"]) == value, case["value"]


def test_year_month_intervals():
    for case in _cases("interval_ym"):
        data = bytes.fromhex(case["wire"])
        value = ifx.IntervalYM(case["value"])
        assert packed.encode_interval(value) == (data, case["qualifier"]), case["value"]
        assert packed.decode_interval(data[2:], case["qualifier"]) == value, case["value"]


def test_interval_value_type():
    value = ifx.IntervalYM(-14)
    assert (value.years, value.remaining_months, str(value)) == (-1, -2, "-1-02")
    assert str(ifx.IfxDateTime(2, 4, month=2, day=29)) == "02-29"


def test_strings():
    assert _one(rows.K_CHAR, b"abc  ") == "abc  "
    assert _one(rows.K_CHAR, b"\x00    ") is None
    assert _one(rows.K_VARCHAR, b"\x03abc") == "abc"
    assert _one(rows.K_VARCHAR, b"\x00") == ""
    assert _one(rows.K_VARCHAR, b"\x01\x00") is None
    assert _one(rows.K_LVARCHAR, b"\x00\x00\x00\x00\x02hi") == "hi"
    assert _one(rows.K_LVARCHAR, b"\x01\x00\x00\x00\x00") is None
    assert _one(rows.K_BOOL, b"\x00\x00\x00\x00\x01\x01") is True
    assert _one(rows.K_BOOL, b"\x01\x00\x00\x00\x00\x00") is None


def test_parameters_are_encoded_by_python_type():
    encode = lambda v: bind.encode_value(v, "iso8859-1")  # noqa: E731
    assert encode(None).data is None
    assert encode(1).type == ifx.SqlType.INT
    assert encode(-2147483648).type == ifx.SqlType.INT8
    assert encode(2**31).type == ifx.SqlType.INT8
    assert encode(2**63).type == ifx.SqlType.DECIMAL
    assert encode(True) == encode("t")
    assert encode("ab").data == b"\x00\x02ab"
    assert encode("x" * 40000).type == ifx.SqlType.TEXT
    assert encode(b"abc").type == ifx.SqlType.BYTE
    assert encode(bytearray(b"abc")).blob == b"abc"

    class Number(int):
        pass

    assert encode(Number(5)) == encode(5)
    with pytest.raises(ifx.DataError):
        encode("中")
    with pytest.raises(ifx.DataError):
        encode(dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
    with pytest.raises(ifx.ProgrammingError):
        encode(object())


def test_bson_round_trip():
    document = {
        "a": 1,
        "b": "zażółć",
        "c": [1.5, None, True],
        "d": {"$numberLong": "7"},
        "e": {"$date": "2026-12-13T10:11:12.345Z"},
        "f": {"$oid": "0123456789abcdef01234567"},
    }
    text = bson.bson_to_json(bson.to_bson(document))
    assert json.loads(text) == {**document, "d": 7}


def test_code_sets():
    assert codeset.encoding_for("en_US.819") == "iso8859-1"
    assert codeset.encoding_for("pl_PL.8859-2") == "iso8859-2"
    assert codeset.encoding_for("en_us.utf8") == "utf-8"
    assert codeset.encoding_for("en_US.57372") == "utf-8"
    assert codeset.encoding_for("pl_PL.cp1250@dict") == "cp1250"
    assert codeset.encoding_for("nonsense.99999") is None


def test_errors_survive_pickle():
    error = ifx.IntegrityError("x", -239, -100, 5, "23000", True)
    copy = pickle.loads(pickle.dumps(error))
    assert (type(copy), copy.sqlcode, copy.isamcode, copy.offset, copy.connection_unusable) == (
        ifx.IntegrityError,
        -239,
        -100,
        5,
        True,
    )


def test_requested_implementation_is_the_one_running():
    import os

    forced = os.environ.get("INFORMIX_THIN_IMPL")
    if forced:
        assert ifx.__impl__ == forced == _codec.implementation
