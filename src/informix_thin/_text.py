"""Values as text, the way an UNLOAD file holds them.

The rules are those of the Informix client library (``deccvasc``, ``rstoi``, ``rstrdate``,
``dtcvasc``, ``incvasc`` and their counterparts), taken over from Informix.Data, which was
checked against it. Behaviour that looks odd is kept: a file has to load into the same
values everywhere.

A blank text is SQL NULL for every type here, as in the client library.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from ._codec.packed import first_field, last_field, leading_width
from .errors import DataError, ProgrammingError
from .types import IfxDateTime, IntervalYM

_MAX_DIGITS = 32  # of a DECIMAL

_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


@dataclass(frozen=True)
class TextFormat:
    """How DATE, DATETIME and numbers are written in an UNLOAD file.

    By default a file follows the connection: the variables given to ``connect(env=...)``.
    The environment of the process and the regional settings of the machine are never used.
    """

    dbdate: str | None = None  #: DBDATE: "MDY4/" (the default), "DMY4.", "Y4MD-" ...
    gl_date: str | None = None  #: GL_DATE, for example "%d.%m.%Y"; only without ``dbdate``
    dbcentury: str | None = None  #: DBCENTURY for two-digit years: "R" (default), "P", "F", "C"
    gl_datetime: str | None = None  #: GL_DATETIME; used for writing only, as in the client library
    decimal_separator: str = "."
    thousands_separator: str = ","  #: accepted when reading, never written
    strict_thousands: bool = True  #: False accepts thousands separators outside groups of three
    reference_date: dt.date | None = None  #: the "today" DBCENTURY counts from

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> TextFormat:
        """The format of a session with these Informix variables."""
        return cls(
            dbdate=env.get("DBDATE") or None,
            gl_date=env.get("GL_DATE") or None,
            dbcentury=env.get("DBCENTURY") or None,
            gl_datetime=env.get("GL_DATETIME") or None,
            strict_thousands=env.get("IFX_NOT_STRICT_THOUS_SEP") != "1",
        )


def _not_numeric() -> DataError:
    return DataError("The text is not a number.", -1213)


# --------------------------------------------------------------------------- numbers

# Like rstoi and rstol, stop at the first blank after the digits.
_INTEGER = re.compile(r" *([+-]?[0-9]+)(?:[ \n]|\Z)")
_HEX = re.compile(r"([+-]?)0[xX]([0-9a-fA-F]+) *(?:\n|\Z)")
_FLOAT = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def parse_integer(text: str, limit: int) -> int | None:
    """SMALLINT and INT. ``-limit - 1`` is refused: it is the NULL of the type."""
    match = _INTEGER.match(text)
    if match is None:
        if not text.strip(" "):
            return None
        raise _not_numeric()
    value = int(match.group(1))
    if not -limit <= value <= limit:
        raise DataError("The number does not fit the column.", -1214 if limit < 65536 else -1215)
    return value


def number_parser(fmt: TextFormat) -> Callable[[str], Decimal | None]:
    """``deccvasc``: thousands separators, an exponent and ``0x`` integers are accepted."""
    point = re.escape(fmt.decimal_separator)
    thousands = fmt.thousands_separator
    whole = "[0-9]*"
    if thousands and thousands != fmt.decimal_separator:
        mark = re.escape(thousands)
        whole = (
            rf"[0-9]{{1,3}}(?:{mark}[0-9]{{3}})+|[0-9]*" if fmt.strict_thousands else rf"(?:[0-9]|{mark})*"
        )
    pattern = re.compile(
        rf"([+-]?)({whole})(?:{point}([0-9]*))?(?:[eE]([+-]?[0-9]*))? *(?:\n|\Z)",
    )

    def parse(text: str) -> Decimal | None:
        text = text.strip(" ")
        if not text:
            return None
        match = pattern.match(text)
        if match is None:
            match = _HEX.match(text)
            if match is None:
                raise _not_numeric()
            number = int(match.group(2), 16) & 0xFFFFFFFFFFFFFFFF
            if number >> 63:
                number -= 1 << 64  # two's complement, as biginttoasc writes it
            return Decimal(-number if match.group(1) == "-" else number)
        sign, before, after, exponent = match.groups()
        if thousands:
            before = before.replace(thousands, "")
        if exponent in (None, "", "+", "-"):
            exponent = "0"
        try:
            value = Decimal(f"{sign}{before or '0'}.{after or '0'}E{exponent}")
        except InvalidOperation:
            raise DataError("The number is too large for a DECIMAL.", -1200) from None
        negative, digits, exp10 = value.as_tuple()
        assert isinstance(exp10, int)
        if len(digits) > _MAX_DIGITS:  # cut, not rounded
            value = Decimal((negative, digits[:_MAX_DIGITS], exp10 + len(digits) - _MAX_DIGITS))
        if value:
            pairs = (value.adjusted() + 2) // 2  # base-100 digits before the decimal point
            if pairs > 63:
                raise DataError("The number is too large for a DECIMAL.", -1200)
            if pairs < -64:
                raise DataError("The number is too small for a DECIMAL.", -1201)
        return value

    return parse


def bigint_parser(fmt: TextFormat) -> Callable[[str], int | None]:
    """INT8 and BIGINT: read like a DECIMAL, then cut toward zero."""
    parse_number = number_parser(fmt)

    def parse(text: str) -> int | None:
        number = parse_number(text)
        if number is None:
            return None
        if not number:
            return 0
        if number.adjusted() < 19:
            value = int(number)
            if -0x7FFFFFFFFFFFFFFF <= value <= 0x7FFFFFFFFFFFFFFF:
                return value
        raise DataError("The number does not fit the column.", -1284)

    return parse


def format_decimal(value: Decimal, floating: bool, fmt: TextFormat) -> str:
    """Always plain digits; a DECIMAL(p) without a scale gets at least one decimal place."""
    text = format(value, "f")
    if floating and "." not in text:
        text += ".0"
    return text if fmt.decimal_separator == "." else text.replace(".", fmt.decimal_separator)


def parse_float(text: str, single: bool, fmt: TextFormat) -> float | None:
    text = text.strip()
    if not text:
        return None
    if fmt.decimal_separator != ".":
        text = text.replace(fmt.decimal_separator, ".")
    if not _FLOAT.fullmatch(text):
        raise _not_numeric()
    value = float(text)
    try:
        if single:
            struct.pack(">f", value)
    except OverflowError:
        value = float("inf")
    if value in (float("inf"), float("-inf")):
        raise DataError("The number does not fit the column.", -1226)
    return value


def format_float(value: float, single: bool, fmt: TextFormat) -> str:
    """The shortest text that reads back as the same number."""
    text = repr(value)
    if single:
        image = struct.pack(">f", value)
        for digits in range(6, 10):
            text = repr(float(f"{value:.{digits}g}"))
            try:
                if struct.pack(">f", float(text)) == image:
                    break
            except OverflowError:  # rounded up past the largest SMALLFLOAT
                continue
    return text if fmt.decimal_separator == "." else text.replace(".", fmt.decimal_separator)


# --------------------------------------------------------------------------- DATE


def _dbdate(fmt: TextFormat) -> tuple[str, int, str]:
    """DBDATE as ``(order of the fields, digits of the year, separator)``."""
    text = fmt.dbdate or "MDY4/"
    order = ""
    year_digits = 4
    separator = None
    i = 0
    while i < len(text):
        c = text[i].upper()
        i += 1
        if c in "DMY":
            order += c
            if c == "Y" and text[i : i + 1] in ("2", "4"):
                year_digits = int(text[i])
                i += 1
        elif separator is None:
            separator = "" if c == "0" else text[i - 1]
    if sorted(order) != ["D", "M", "Y"]:
        raise ProgrammingError(f"DBDATE {text!r} must name a month, a day and a year", -1212)
    return order, year_digits, "/" if separator is None else separator


def _expand_year(year: int, digits: int, fmt: TextFormat, month: int = 1, day: int = 1) -> int:
    """DBCENTURY: the century of a one- or two-digit year."""
    if digits >= 3:
        return year
    today = fmt.reference_date or dt.date.today()
    year += today.year // 100 * 100
    rule = (fmt.dbcentury or "R")[0].upper()
    month = month if 1 <= month <= 12 else 1
    day = min(max(day, 1), 28)
    if rule == "P" and dt.date(year, month, day) > today:
        return year - 100
    if rule == "F" and dt.date(year, month, day) < today:
        return year + 100
    if rule == "C":
        candidates = (year, year - 100, year + 100)
        return min(candidates, key=lambda y: abs(dt.date(y, month, day) - today))
    return year


def _make_date(year: int, digits: int, month: int, day: int, fmt: TextFormat) -> dt.date:
    year = _expand_year(year, digits, fmt, month, day)
    if not 1 <= year <= 9999:
        raise DataError("The year in the date is invalid.", -1204)
    if not 1 <= month <= 12:
        raise DataError("The month in the date is invalid.", -1205)
    if not 1 <= day <= calendar.monthrange(year, month)[1]:
        raise DataError("The day in the date is invalid.", -1206)
    return dt.date(year, month, day)


def _match_name(text: str, pos: int, names: list[str]) -> tuple[int, int]:
    """``(1-based index, end)`` of the full or three-letter name at ``pos``; index 0 if none."""
    rest = text[pos : pos + 9].lower()
    for number, name in enumerate(names, 1):
        for candidate in (name, name[:3]):
            if rest.startswith(candidate):
                return number, pos + len(candidate)
    return 0, pos


_DIGITS = re.compile("[0-9]+")


def date_parser(fmt: TextFormat) -> Callable[[str], dt.date | None]:
    """``rstrdate``: any run of other characters separates the fields, the month may be
    spelled out, and fields without separators are read at fixed widths."""
    if fmt.gl_date and not fmt.dbdate:
        return _gl_date_parser(fmt.gl_date, fmt)
    order = _dbdate(fmt)[0]
    blame = {"Y": ("year", -1204), "M": ("month", -1205), "D": ("day", -1206)}

    def parse(text: str) -> dt.date | None:
        text = text.strip(" ")
        if not text:
            return None
        size = len(text)
        values = {"Y": 0, "M": 0, "D": 0}
        year_digits = 0
        year_alone = False
        pos = 0
        for index, field in enumerate(order):
            before = pos
            named = 0
            while pos < size and not "0" <= text[pos] <= "9":
                if field == "M":
                    named, pos = _match_name(text, pos, _MONTHS)
                    if named:
                        break
                pos += 1
            if named:
                values["M"] = named
                continue
            run = _DIGITS.match(text, pos)
            if run is None:
                name, code = blame[field]
                raise DataError(f"The {name} in the date is invalid.", code)
            left = len(order) - 1 - index
            width = 2
            if field == "Y":
                # Run together with its neighbours, the year takes what they leave of the digits.
                separate = len(_DIGITS.findall(text, pos)) > left
                width = 4 if separate else min(4, max(run.end() - pos - 2 * left, 1))
            start = pos
            pos = min(run.end(), start + width)
            values[field] = int(text[start:pos])
            if field == "Y":
                year_digits = pos - start
                year_alone = (start > before or index == 0) and not (left and pos < run.end())
        if year_digits < 4 and _DIGITS.search(text, pos):
            raise DataError("The year in the date is invalid.", -1204)
        if pos < size:
            raise DataError("The text does not match the date format.", -1218)
        if not year_alone and year_digits not in (2, 4):
            raise DataError("The year in the date is invalid.", -1204)
        return _make_date(values["Y"], year_digits, values["M"], values["D"], fmt)

    return parse


def _gl_date_parser(pattern: str, fmt: TextFormat) -> Callable[[str], dt.date | None]:
    def mismatch() -> DataError:
        return DataError("The text does not match the date format.", -1218)

    def parse(text: str) -> dt.date | None:
        text = text.strip(" ")
        if not text:
            return None
        year = month = day = digits = 0
        pos = 0

        def number(width: int) -> tuple[int, int]:
            nonlocal pos
            match = re.compile(rf" *([0-9]{{1,{width}}})").match(text, pos)
            if match is None:
                raise mismatch()
            pos = match.end()
            return int(match.group(1)), len(match.group(1))

        directives = iter(pattern)
        for c in directives:
            code = next(directives, None) if c == "%" else None
            if code is None or code == "%":
                if text[pos : pos + 1] != c:
                    raise mismatch()
                pos += 1
            elif code in "de":
                day = number(2)[0]
            elif code == "m":
                month = number(2)[0]
            elif code == "y":
                year, digits = number(2)
            elif code == "Y":
                year, digits = number(4)[0], 4  # a full year: DBCENTURY does not apply
            elif code in "bhBaA":
                found, pos = _match_name(text, pos, _MONTHS if code in "bhB" else _DAYS)
                if not found:
                    raise mismatch()
                if code in "bhB":
                    month = found
            elif code in "nt":
                while text[pos : pos + 1].isspace():
                    pos += 1
            else:
                raise mismatch()
        # What follows the format is ignored, as in the client library.
        return _make_date(year, digits or 4, month, day, fmt)

    return parse


def date_formatter(fmt: TextFormat) -> Callable[[dt.date], str]:
    """``rdatestr``."""
    if fmt.gl_date and not fmt.dbdate:
        pattern = fmt.gl_date
        return lambda value: _strftime(pattern, dt.datetime.combine(value, dt.time()), 0)
    order, year_digits, separator = _dbdate(fmt)
    fields = {
        "Y": "{0.year:04d}" if year_digits == 4 else "{1:02d}",
        "M": "{0.month:02d}",
        "D": "{0.day:02d}",
    }
    template = separator.replace("{", "{{").replace("}", "}}").join(fields[c] for c in order)
    return lambda value: template.format(value, value.year % 100)


def _strftime(pattern: str, value: dt.datetime, fraction_digits: int) -> str:
    """GL_DATE and GL_DATETIME. Not ``strftime``: its names follow the locale."""
    month = _MONTHS[value.month - 1].capitalize()
    day = _DAYS[value.weekday()].capitalize()
    known = {
        "d": f"{value.day:02d}",
        "e": f"{value.day:2d}",
        "m": f"{value.month:02d}",
        "y": f"{value.year % 100:02d}",
        "Y": f"{value.year:04d}",
        "b": month[:3],
        "h": month[:3],
        "B": month,
        "a": day[:3],
        "A": day,
        "j": f"{value.timetuple().tm_yday:03d}",
        "H": f"{value.hour:02d}",
        "I": f"{value.hour % 12 or 12:02d}",
        "M": f"{value.minute:02d}",
        "S": f"{value.second:02d}",
        "p": "AM" if value.hour < 12 else "PM",
        "T": f"{value:%H:%M:%S}",
        "R": f"{value:%H:%M}",
        "n": "\n",
        "t": "\t",
        "%": "%",
    }

    def expand(match: re.Match) -> str:
        code = match.group(1)
        if code[0] == "F":
            digits = int(code[1:] or fraction_digits)
            return f"{value.microsecond:06d}".ljust(digits, "0")[:digits]
        return known.get(code, match.group())

    return re.sub(r"%(F[0-9]?|.)", expand, pattern, flags=re.DOTALL)


# --------------------------------------------------------------------------- DATETIME, INTERVAL

_NAMES = {0: "year", 2: "month", 4: "day", 6: "hour", 8: "minute", 10: "second"}
_BEFORE = {2: "-", 4: "-", 6: " ", 8: ":", 10: ":"}
_MICROSECONDS = {4: 86_400_000_000, 6: 3_600_000_000, 8: 60_000_000, 10: 1_000_000}


def _fields_parser(qual: int) -> Callable[[str], dict[str, int] | None]:
    """The fields a qualifier names, in the ANSI form; ``None`` for a blank text."""
    first, last = first_field(qual), last_field(qual)
    width = leading_width(qual)
    digits = max(0, last - 10)
    names = [_NAMES[code] for code in range(first, min(last, 10) + 1, 2)]
    pattern = ""
    for code in range(first, min(last, 10) + 1, 2):
        if code == first:
            pattern = f"([0-9]{{1,{width}}})"
        else:
            pattern += f"{' +' if code == 6 else ' *' + _BEFORE[code]}([0-9]{{1,2}})"
    if digits:
        pattern += rf"{' *[.]' if names else '[.]?'}([0-9]{{1,{digits}}})"
        names.append("microsecond")
    compiled = re.compile(pattern)
    too_long = re.compile(f"[0-9]{{{width + 1}}}")

    def parse(text: str) -> dict[str, int] | None:
        text = text.strip(" ")
        if not text:
            return None
        match = compiled.fullmatch(text)
        if match is None:
            if first <= 10 and too_long.match(text):
                raise DataError("There are too many digits in the first field.", -1261)
            if compiled.match(text):
                raise DataError("There are extra characters at the end of the value.", -1264)
            raise DataError("The text is not a DATETIME or INTERVAL of the column's type.", -1262)
        groups = match.groups()
        values = {name: int(group) for name, group in zip(names, groups, strict=True)}
        if digits:
            values["microsecond"] = int(groups[-1].ljust(6, "0"))
        if names[0] == "year":
            values["year_digits"] = len(groups[0])
        return values

    return parse


def _out_of_range() -> DataError:
    return DataError("A field of the value is out of range.", -1263)


def datetime_parser(qual: int, fmt: TextFormat) -> Callable[[str], IfxDateTime | None]:
    """``dtcvasc``. The result holds just the fields of the qualifier."""
    first, last = first_field(qual), last_field(qual)
    parse_fields = _fields_parser(qual)

    def parse(text: str) -> IfxDateTime | None:
        values = parse_fields(text)
        if values is None:
            return None
        if "year" in values:
            values["year"] = _expand_year(values["year"], values.pop("year_digits"), fmt)
        # A leap year and a long month stand in for fields the column does not have.
        year, month = values.get("year", 2000), values.get("month", 1)
        if not (1 <= year <= 9999 and 1 <= month <= 12):
            raise _out_of_range()
        if not 1 <= values.get("day", 1) <= calendar.monthrange(year, month)[1]:
            raise _out_of_range()
        if values.get("hour", 0) > 23 or values.get("minute", 0) > 59 or values.get("second", 0) > 59:
            raise _out_of_range()
        return IfxDateTime(first, last, **values)

    return parse


def datetime_formatter(qual: int, fmt: TextFormat) -> Callable[[object], str]:
    """``dttoasc``, for any Python value a DATETIME column is fetched as."""
    first, last = first_field(qual), last_field(qual)
    digits = max(0, last - 10)
    if fmt.gl_datetime:
        pattern = fmt.gl_datetime

        def with_pattern(value: object) -> str:
            date = [getattr(value, name, None) or 1 for name in ("year", "month", "day")]
            names = ("hour", "minute", "second", "microsecond")
            time = [getattr(value, name, None) or 0 for name in names]
            return _strftime(pattern, dt.datetime(*date, *time), digits)  # type: ignore[arg-type]

        return with_pattern

    template = ""
    for code in range(first, min(last, 10) + 1, 2):
        if code != first:
            template += _BEFORE[code]
        template += f"{{0.{_NAMES[code]}:{'04d' if code == 0 else '02d'}}}"
    if not digits:
        return template.format
    template += ".{0.microsecond:06d}"
    cut = digits - 6  # negative: the last digit of the microseconds is always dropped
    return lambda value: template.format(value)[:cut]


def interval_parser(qual: int) -> Callable[[str], dt.timedelta | IntervalYM | None]:
    """``incvasc``. Only the leading field may exceed its usual range."""
    first = first_field(qual)
    parse_fields = _fields_parser(qual)
    limits = {"month": 11, "hour": 23, "minute": 59, "second": 59}
    limits.pop(_NAMES.get(first, ""), None)

    def parse(text: str) -> dt.timedelta | IntervalYM | None:
        text = text.strip(" ")
        negative = text.startswith("-")
        values = parse_fields(text[1:] if negative else text)
        if values is None:
            if negative:
                raise DataError("The text is not a DATETIME or INTERVAL of the column's type.", -1262)
            return None
        for name, most in limits.items():
            if values.get(name, 0) > most:
                raise _out_of_range()
        result: dt.timedelta | IntervalYM
        if first < 4:
            result = IntervalYM.of(values.get("year", 0), values.get("month", 0))
        else:
            result = dt.timedelta(
                days=values.get("day", 0),
                hours=values.get("hour", 0),
                minutes=values.get("minute", 0),
                seconds=values.get("second", 0),
                microseconds=values.get("microsecond", 0),
            )
        return -result if negative else result

    return parse


def interval_formatter(qual: int) -> Callable[[dt.timedelta | IntervalYM], str]:
    """``intoasc`` without its padding."""
    first, last = first_field(qual), last_field(qual)

    def year_month(value: IntervalYM) -> str:
        months = abs(value.months)
        sign = "-" if value.months < 0 else ""
        if first == 2:
            return f"{sign}{months}"
        return f"{sign}{months // 12}" + (f"-{months % 12:02d}" if last == 2 else "")

    def day_time(value: dt.timedelta) -> str:
        negative = value < dt.timedelta(0)
        rest = abs(value) // dt.timedelta(microseconds=1)
        text = "-" if negative else ""
        for code in range(first, min(last, 10) + 1, 2):
            number, rest = divmod(rest, _MICROSECONDS[code])
            text += str(number) if code == first else f"{_BEFORE[code]}{number:02d}"
        if last > 10:
            text += f".{rest:06d}"[: last - 9]
        return text

    return year_month if first < 4 else day_time  # type: ignore[return-value]
