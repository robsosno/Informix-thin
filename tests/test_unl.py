"""LOAD and UNLOAD without a server: the file format and the text of every type.

The expectations of the conversions come from the tests of Informix.Data, where they were
recorded from the Informix client library.
"""

from __future__ import annotations

import datetime as dt
import io
import pickle
from decimal import Decimal

import pytest

import informix_thin as ifx
from informix_thin import TextFormat, _text, _unl
from informix_thin._codec.bind import BindValue, encode_value
from informix_thin._codec.packed import decode_datetime, qualifier
from informix_thin._protocol.describe import Column
from informix_thin.types import SqlType

TODAY = dt.date(2026, 9, 6)


def fmt(**options) -> TextFormat:
    return TextFormat(reference_date=TODAY, **options)


def column(kind: int, length: int = 0) -> Column:
    return Column("c", kind, kind, length)


# --------------------------------------------------------------------------- the file


def records(text: str, newline: str | None = "\n") -> list:
    return list(_unl.read_records(io.StringIO(text, newline=newline), "|"))


@pytest.mark.parametrize("newline", ["\n", ""])
@pytest.mark.parametrize(
    "value",
    [
        *("", " ", "  ", "\\", "\\ ", "\\\\", "a|b\\c", "|", "two\nlines", "\n", "\n\n", "a\\\n"),
        *("crlf\r\nline", "ends with cr\r", "cr\rinside", "\r", "\\\r", "x" * 70_000),
    ],
)
def test_text_survives_the_file(value, newline):
    line = f"{_unl._escape(value, '|')}|1|\n"
    assert records(line + "|2|\n" + line, newline) == [[value, "1"], [None, "2"], [value, "1"]]


def test_what_the_reader_accepts():
    assert records("") == records("\n\r\n\n") == []
    assert records("1|a|\r\n\r\n2|b\r\n3|x\\\r\ny|") == [["1", "a"], ["2", "b"], ["3", "x\ny"]]
    assert records("||\n|") == [[None, None], [None]]
    assert records("1|\\|") == [["1", "|"]]
    assert records("1|a\\") == [["1", "a\\"]]  # a lone backslash at the end of the file
    assert records("1|a\\\n") == [["1", "a\n"]]
    assert records("1|2\r") == [["1", "2"]]
    assert records("\\ x|\\a\\ |") == [[" x", "a "]]


@pytest.mark.parametrize("delimiter", ["\\", "\n", "\r", "7", "a", "F", "", "||"])
def test_delimiters_informix_forbids(delimiter):
    with pytest.raises(ifx.ProgrammingError, match="delimiter"):
        _unl._check_options(delimiter, 1)


# --------------------------------------------------------------------------- every type, both ways

YEAR, MONTH, DAY, HOUR, MINUTE, SECOND = 0, 2, 4, 6, 8, 10

VALUES = [
    (column(SqlType.CHAR, 5), "ab   ", "ab"),
    (column(SqlType.CHAR, 5), "     ", ""),
    (column(SqlType.VARCHAR, (2 << 8) | 20), "ab  ", "ab  "),
    (column(SqlType.LVARCHAR, 20), "ab  ", "ab  "),
    (column(SqlType.SMALLINT, 2), -5, "-5"),
    (column(SqlType.INT, 4), 123456, "123456"),
    (column(SqlType.BIGINT, 8), -9876543210, "-9876543210"),
    (column(SqlType.DECIMAL, (12 << 8) | 2), Decimal("12.50"), "12.50"),
    (column(SqlType.MONEY, (16 << 8) | 2), Decimal("-0.50"), "-0.50"),
    (column(SqlType.DECIMAL, (16 << 8) | 255), Decimal("100"), "100.0"),
    (column(SqlType.DECIMAL, (16 << 8) | 255), Decimal("1E+40"), "1" + "0" * 40 + ".0"),
    (column(SqlType.DECIMAL, (16 << 8) | 255), Decimal("-1.5E-40"), "-0." + "0" * 39 + "15"),
    (column(SqlType.FLOAT, 8), 0.1, "0.1"),
    (column(SqlType.FLOAT, 8), 1e300, "1e+300"),
    (column(SqlType.SMALLFLOAT, 4), 0.10000000149011612, "0.1"),
    (column(SqlType.SMALLFLOAT, 4), 3.4028234663852886e38, "3.4028235e+38"),
    (column(SqlType.BOOLEAN, 1), True, "t"),
    (column(SqlType.BOOLEAN, 1), False, "f"),
    (column(SqlType.DATE, 4), dt.date(2008, 12, 31), "12/31/2008"),
    (column(SqlType.DATE, 4), dt.date(1, 2, 3), "02/03/0001"),
    (
        column(SqlType.DATETIME, qualifier(YEAR, MINUTE)),
        dt.datetime(2008, 12, 31, 13, 34),
        "2008-12-31 13:34",
    ),
    (
        column(SqlType.DATETIME, qualifier(YEAR, 13)),
        dt.datetime(2008, 12, 31, 13, 34, 5, 120000),
        "2008-12-31 13:34:05.120",
    ),
    (column(SqlType.DATETIME, qualifier(YEAR, DAY)), dt.date(2008, 12, 31), "2008-12-31"),
    (column(SqlType.DATETIME, qualifier(HOUR, MINUTE)), dt.time(7, 5), "07:05"),
    (column(SqlType.DATETIME, qualifier(SECOND, 15)), dt.time(0, 0, 5, 120), "05.00012"),
    (column(SqlType.DATETIME, qualifier(YEAR, YEAR)), ifx.IfxDateTime(0, 0, year=2020), "2020"),
    (column(SqlType.DATETIME, qualifier(MONTH, DAY)), ifx.IfxDateTime(2, 4, month=2, day=29), "02-29"),
    (column(SqlType.DATETIME, qualifier(DAY, HOUR)), ifx.IfxDateTime(4, 6, day=9, hour=10), "09 10"),
    (column(SqlType.DATETIME, qualifier(12, 13)), ifx.IfxDateTime(12, 13, microsecond=120000), ".120"),
    (
        column(SqlType.INTERVAL, qualifier(DAY, MINUTE, 3)),
        dt.timedelta(days=12, hours=3, minutes=4),
        "12 03:04",
    ),
    (
        column(SqlType.INTERVAL, qualifier(DAY, MINUTE, 3)),
        -dt.timedelta(days=12, hours=3, minutes=4),
        "-12 03:04",
    ),
    (column(SqlType.INTERVAL, qualifier(DAY, MINUTE, 3)), dt.timedelta(minutes=-4), "-0 00:04"),
    (
        column(SqlType.INTERVAL, qualifier(MINUTE, 12, 3)),
        dt.timedelta(hours=2, minutes=5, seconds=6, milliseconds=780),
        "125:06.78",
    ),
    (column(SqlType.INTERVAL, qualifier(HOUR, HOUR, 5)), dt.timedelta(hours=99999), "99999"),
    (column(SqlType.INTERVAL, qualifier(12, 15, 2)), dt.timedelta(microseconds=5000), ".00500"),
    (column(SqlType.INTERVAL, qualifier(YEAR, MONTH, 4)), ifx.IntervalYM.of(12, 7), "12-07"),
    (column(SqlType.INTERVAL, qualifier(YEAR, MONTH, 4)), ifx.IntervalYM(-43), "-3-07"),
    (column(SqlType.INTERVAL, qualifier(MONTH, MONTH, 4)), ifx.IntervalYM(1234), "1234"),
]


@pytest.mark.parametrize("col,value,text", VALUES, ids=[f"{v[0].type}-{v[2][:20]}" for v in VALUES])
def test_a_value_is_written_by_its_column_type_and_reads_back(col, value, text):
    formatter, parse = _unl.column_text(col, TextFormat(), "utf-8")
    assert formatter(value) == text
    found = parse(text)
    if isinstance(found, BindValue):
        assert found.data is not None
        if col.type == SqlType.DATETIME:
            found = decode_datetime(found.data[2:], found.precision)
        else:
            found = found.data[2:].decode()
            value = value.rstrip() if col.type == SqlType.CHAR else value
    elif col.type == SqlType.SMALLFLOAT:
        found = value if abs(found - value) <= abs(value) * 1e-7 else found
    assert found == value


@pytest.mark.parametrize("kind", [SqlType.SMALLINT, SqlType.DECIMAL, SqlType.FLOAT, SqlType.BOOLEAN])
def test_a_blank_field_of_these_types_is_null(kind):
    assert _unl.column_text(column(kind), TextFormat(), "utf-8")[1]("  ") is None


@pytest.mark.parametrize(
    "kind", [SqlType.TEXT, SqlType.BYTE, SqlType.CLOB, SqlType.BLOB, SqlType.JSON, SqlType.BSON, SqlType.ROW]
)
def test_types_a_file_cannot_hold(kind):
    with pytest.raises(ifx.NotSupportedError, match=f"'c' .{SqlType.NAMES.get(kind, kind)}"):
        _unl.column_text(column(kind), TextFormat(), "utf-8")


@pytest.mark.parametrize(
    "col,text",
    [
        (column(SqlType.CHAR, 5), "abcdef"),
        (column(SqlType.CHAR, 5), "ąęść"),  # bytes count, not characters
        (column(SqlType.VARCHAR, (2 << 8) | 20), "x" * 21),
        (column(SqlType.LVARCHAR, 100), "x" * 101),
        (column(SqlType.LVARCHAR, 32739), "x" * 40000),
        (column(SqlType.SMALLFLOAT), "1e300"),
        (column(SqlType.FLOAT), "1e999"),
        (column(SqlType.FLOAT), "nan"),
        (column(SqlType.FLOAT), "1_000"),
        (column(SqlType.BOOLEAN), "x"),
    ],
)
def test_a_value_that_does_not_fit_the_column(col, text):
    with pytest.raises(ifx.DataError):
        _unl.column_text(col, TextFormat(), "utf-8")[1](text)


# --------------------------------------------------------------------------- numbers


def code_of(parse, text: str) -> int:
    with pytest.raises(ifx.DataError) as info:
        parse(text)
    return info.value.sqlcode


@pytest.mark.parametrize(
    "text,expected",
    [
        *(("123.45", "123.45"), ("-0.5", "-0.5"), ("+7", "7"), ("1e10", "10000000000"), ("1E+10", "1e10")),
        *(("1e-5", "0.00001"), (".5", "0.5"), ("5.", "5"), ("0", "0"), ("-0", "0"), ("000123", "123")),
        *(("1,234", "1234"), ("1,234,567", "1234567"), ("  42  ", "42"), ("0x1f", "31"), ("0X10", "16")),
        *(("1e", "1"), ("-0x10", "-16"), ("0xffffffffffffff85", "-123"), ("", None), ("   ", None)),
        ("12345678901234567890123456789012345678", "12345678901234567890123456789012000000"),
    ],
)
def test_decimal(text, expected):
    assert _text.number_parser(TextFormat())(text) == (expected and Decimal(expected))


@pytest.mark.parametrize(
    "text,code",
    [
        *(("abc", -1213), ("1eX", -1213), ("1,23,4", -1213), ("12,34.5", -1213), ("1 234", -1213)),
        *(("1.2.3", -1213), ("--5", -1213), ("1-", -1213), ("0xzz", -1213), ("1234,567", -1213)),
        *(("1e300", -1200), ("1e-300", -1201), ("1e99999999999999999999", -1200)),
    ],
)
def test_decimal_errors(text, code):
    assert code_of(_text.number_parser(TextFormat()), text) == code


def test_separators():
    assert _text.number_parser(TextFormat(strict_thousands=False))("1,23,4") == 1234
    european = TextFormat(decimal_separator=",", thousands_separator=".")
    assert _text.number_parser(european)("1.234,5") == Decimal("1234.5")
    assert _text.format_decimal(Decimal("1234.50"), False, european) == "1234,50"
    assert _text.number_parser(TextFormat(decimal_separator=","))("1234,5") == Decimal("1234.5")
    assert _text.format_float(0.25, False, european) == "0,25"
    assert _text.parse_float("0,25", False, european) == 0.25


@pytest.mark.parametrize("text,expected", [("42", 42), ("-5", -5), ("+5", 5), (" 42 ", 42), ("4 2", 4)])
def test_smallint(text, expected):
    assert _text.parse_integer(text, 32767) == expected


def test_integer_limits():
    for limit, code in ((32767, -1214), (2147483647, -1215)):

        def parse(text, limit=limit):
            return _text.parse_integer(text, limit)

        assert parse(str(limit)) == limit and parse(str(-limit)) == -limit
        assert parse("") is None
        # The most negative number is the NULL of the type.
        assert code_of(parse, str(limit + 1)) == code_of(parse, str(-limit - 1)) == code
        assert code_of(parse, "42x") == code_of(parse, "abc") == -1213


@pytest.mark.parametrize(
    "text,expected",
    [
        *(("123", 123), ("-123", -123), ("5.9", 5), ("-5.9", -5), ("1e3", 1000), ("2.5e2", 250)),
        *(("1500e-3", 1), ("1,234", 1234), ("0x1f", 31), ("  42  ", 42), (".0284722", 0), ("", None)),
        *(("1.5e-13", 0), ("9223372036854775807", 9223372036854775807)),
    ],
)
def test_bigint(text, expected):
    assert _text.bigint_parser(TextFormat())(text) == expected


@pytest.mark.parametrize(
    "text,code",
    [("abc", -1213), ("9223372036854775808", -1284), ("-9223372036854775808", -1284), ("1e19", -1284)],
)
def test_bigint_errors(text, code):
    assert code_of(_text.bigint_parser(TextFormat()), text) == code


# --------------------------------------------------------------------------- DATE


@pytest.mark.parametrize(
    "dbdate,text,expected",
    [
        (None, "12/31/2008", (2008, 12, 31)),
        (None, "1/2/08", (2008, 1, 2)),
        (None, "1-2-08", (2008, 1, 2)),
        (None, "1.2.2008", (2008, 1, 2)),
        (None, "12312008", (2008, 12, 31)),
        (None, "  12/31/2008  ", (2008, 12, 31)),
        (None, "2/29/2008", (2008, 2, 29)),
        (None, "1.2.345", (345, 1, 2)),
        ("DMY2.", "31/12/2008", (2008, 12, 31)),
        ("Y4MD-", "2008-12-31", (2008, 12, 31)),
        ("Y4MD-", "180122", (2018, 1, 22)),
        ("DMY2.", "31 Dec 2008", (2008, 12, 31)),
        ("DMY2.", "31 december 2008", (2008, 12, 31)),
    ],
)
def test_date(dbdate, text, expected):
    assert _text.date_parser(fmt(dbdate=dbdate))(text) == dt.date(*expected)


@pytest.mark.parametrize(
    "text,code",
    [
        *(("2008-12-31", -1204), ("31/12/2008", -1205), ("13/1/2008", -1205), ("2/30/2008", -1206)),
        *(("1231908", -1204), ("12/31/2008 extra", -1218), ("x", -1205), ("1", -1206), ("1/2", -1204)),
    ],
)
def test_date_errors(text, code):
    assert code_of(_text.date_parser(fmt()), text) == code


@pytest.mark.parametrize(
    "dbdate,expected",
    [
        *(("MDY4/", "12/31/2008"), ("DMY2.", "31.12.08"), ("Y4MD-", "2008-12-31"), ("MDY40", "12312008")),
        *(("DMY4-", "31-12-2008"), ("dmy4{", "31{12{2008")),
    ],
)
def test_dbdate(dbdate, expected):
    assert _text.date_formatter(fmt(dbdate=dbdate))(dt.date(2008, 12, 31)) == expected


def test_incomplete_dbdate():
    for build in (_text.date_parser, _text.date_formatter):
        with pytest.raises(ifx.ProgrammingError) as info:
            build(fmt(dbdate="MD/"))
        assert info.value.sqlcode == -1212


@pytest.mark.parametrize(
    "rule,year,expected",
    [
        *((None, "08", 2008), (None, "68", 2068), ("R", "68", 2068), ("P", "08", 2008), ("P", "68", 1968)),
        *(("F", "08", 2108), ("F", "68", 2068), ("C", "08", 2008), ("C", "68", 2068), ("C", "90", 1990)),
    ],
)
def test_dbcentury(rule, year, expected):
    assert _text.date_parser(fmt(dbcentury=rule))(f"1/2/{year}") == dt.date(expected, 1, 2)


@pytest.mark.parametrize(
    "pattern,text",
    [
        *(("%d.%m.%Y", "31.12.2008"), ("%Y-%m-%d", "2008-12-31"), ("%d %b %Y", "31 Dec 2008")),
        *(("%m/%d/%y", "12/31/08"), ("%A, %e %B %Y", "Wednesday, 31 December 2008")),
    ],
)
def test_gl_date(pattern, text):
    date = dt.date(2008, 12, 31)
    assert _text.date_formatter(fmt(gl_date=pattern))(date) == text
    assert _text.date_parser(fmt(gl_date=pattern))(text) == date
    # DBDATE wins.
    assert _text.date_formatter(fmt(gl_date=pattern, dbdate="MDY4/"))(date) == "12/31/2008"


def test_gl_date_takes_a_full_year_literally():
    assert _text.date_parser(fmt(gl_date="%d.%m.%Y"))("20.8.76") == dt.date(76, 8, 20)
    assert _text.date_parser(fmt(gl_date="%d.%m.%y"))("20.8.76") == dt.date(2076, 8, 20)
    assert code_of(_text.date_parser(fmt(gl_date="%d.%m.%Y")), "20/8/76") == -1218


# --------------------------------------------------------------------------- DATETIME, INTERVAL


@pytest.mark.parametrize(
    "text,first,last,expected",
    [
        ("2008-12-31 10:20:30.5", YEAR, 15, "2008-12-31 10:20:30.50000"),
        ("2008-2-3 4:5:6", YEAR, SECOND, "2008-02-03 04:05:06"),
        ("  2008-12-31 10:20:30  ", YEAR, SECOND, "2008-12-31 10:20:30"),
        ("08-12-31 10:20:30", YEAR, SECOND, "2008-12-31 10:20:30"),
    ],
)
def test_datetime(text, first, last, expected):
    qual = qualifier(first, last)
    value = _text.datetime_parser(qual, fmt())(text)
    assert _text.datetime_formatter(qual, fmt())(value) == expected


@pytest.mark.parametrize(
    "text,first,last,code",
    [
        ("2008-12-31 10:20", YEAR, SECOND, -1262),
        ("garbage", YEAR, SECOND, -1262),
        ("2008-13-31", YEAR, DAY, -1263),
        ("2009-02-29", YEAR, DAY, -1263),
        ("24:00", HOUR, MINUTE, -1263),
        ("2008-12-31 10:20:30", YEAR, DAY, -1264),
        ("2008-12-31 10:20:30 extra", YEAR, SECOND, -1264),
        ("20081-12-31", YEAR, DAY, -1261),
    ],
)
def test_datetime_errors(text, first, last, code):
    assert code_of(_text.datetime_parser(qualifier(first, last), fmt()), text) == code


def test_gl_datetime_is_for_writing_only():
    pattern = fmt(gl_datetime="%d/%m/%Y %I:%M:%S %p %F3")
    qual = qualifier(YEAR, 15)
    write = _text.datetime_formatter(qual, pattern)
    assert write(dt.datetime(2008, 12, 31, 22, 20, 30, 123450)) == "31/12/2008 10:20:30 PM 123"
    assert code_of(_text.datetime_parser(qual, pattern), "31/12/2008 10:20:30 PM 123") == -1262


def test_interval_errors():
    parse = _text.interval_parser(qualifier(DAY, SECOND, 2))
    assert parse("") is None
    assert code_of(parse, "garbage") == code_of(parse, "5 03:24") == code_of(parse, "-") == -1262
    assert code_of(parse, "5 24:00:00") == -1263
    assert code_of(parse, "100 00:00:00") == -1261
    assert code_of(_text.interval_parser(qualifier(YEAR, MONTH, 4)), "3-12") == -1263


def test_the_connection_settings_choose_the_format():
    variables = {"DBDATE": "DMY4.", "DBCENTURY": "P", "IFX_NOT_STRICT_THOUS_SEP": "1", "GL_DATE": ""}
    assert TextFormat.from_env(variables) == TextFormat(dbdate="DMY4.", dbcentury="P", strict_thousands=False)


def test_load_error_survives_pickle():
    error = _unl._load_error(ifx.IntegrityError("duplicate", -268, -100), 7)
    error = pickle.loads(pickle.dumps(error))
    assert type(error) is ifx.LoadError and isinstance(error, ifx.DatabaseError)
    assert (error.row, error.column, error.sqlcode, error.isamcode) == (7, None, -268, -100)
    # A locked table refuses whichever row comes first.
    assert _unl._load_error(ifx.OperationalError("locked", -271, -113), 7).row == 0


def test_values_go_through_the_usual_binding():
    _, parse = _unl.column_text(column(SqlType.DATE), TextFormat(), "utf-8")
    assert encode_value(parse("12/31/1899"), "utf-8") == BindValue(SqlType.DATE, bytes(4), 4)
