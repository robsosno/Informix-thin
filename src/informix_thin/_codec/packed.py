"""Packed decimal: DECIMAL, MONEY, DATETIME and INTERVAL.

The wire form is ``[exponent byte][base-100 digits]``. A positive value has the high bit of
the exponent byte set; a negative value stores the digits in 100's complement with the
exponent byte inverted. NULL is a zero exponent byte with no digits.

DATETIME and INTERVAL are the same packed number with the decimal point right after the
SECOND field, so the fields sit at fixed base-100 positions: seconds at 100**0, minutes at
100**1, then hour, day, month and two positions for the year. Fractions follow the point.

All ``Decimal`` objects are built from text, never with arithmetic: the default decimal
context would silently round to 28 digits.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from ..types import IfxDateTime, IntervalYM

_PAIRS = tuple(f"{i:02d}" for i in range(100))

#: DECIMAL(p) with no fixed scale reports this scale.
FLOATING_SCALE = 255

_MAX_DIGIT_BYTES = 16


def _complement(digits: bytearray) -> None:
    """100's complement in place (negative values)."""
    digit = 100
    for i in range(len(digits) - 1, -1, -1):
        if digits[i] != 0 or digit != 100:
            digits[i] = digit - digits[i]
            digit = 99


def _split(data: bytes) -> tuple[bool, int, bytes] | None:
    """``(negative, base-100 exponent, digit bytes)``; ``None`` for NULL."""
    if not data or (data[0] == 0 and (len(data) < 2 or data[1] == 0)):
        return None
    exponent = data[0]
    digits = data[1:]
    negative = not exponent & 0x80
    if negative:
        buffer = bytearray(digits)
        _complement(buffer)
        digits = bytes(buffer)
        exponent ^= 0x7F
    return negative, (exponent & 0x7F) - 64, digits


def decode_decimal(data: bytes, scale: int = FLOATING_SCALE) -> Decimal | None:
    """Decode a DECIMAL or MONEY value, padded to the column's fixed scale if it has one."""
    parts = _split(data)
    if parts is None:
        return None
    negative, exponent, digits = parts
    text = "".join([_PAIRS[d] for d in digits])
    point = 2 * exponent  # number of decimal digits before the decimal point
    if point >= len(text):
        whole = text + "0" * (point - len(text))
        fraction = ""
    elif point > 0:
        whole = text[:point]
        fraction = text[point:]
    else:
        whole = ""
        fraction = "0" * -point + text
    whole = whole.lstrip("0") or "0"
    fraction = fraction.rstrip("0")
    if scale != FLOATING_SCALE and len(fraction) < scale:
        fraction += "0" * (scale - len(fraction))
    if negative and (whole != "0" or fraction.strip("0")):
        whole = "-" + whole
    return Decimal(f"{whole}.{fraction}" if fraction else whole)


def _pack(negative: bool, exponent: int, digits: bytearray) -> bytes:
    """``[length:int16][exponent byte][digits]`` as used in bind data."""
    if not -64 <= exponent <= 63:
        raise ValueError("the value is outside the range of an Informix DECIMAL")
    head = (exponent + 64) & 0x7F
    if negative:
        _complement(digits)
        head = head ^ 0x7F if digits else head | 0x80
    else:
        head |= 0x80
    length = len(digits) + 1
    return bytes((length >> 8, length & 0xFF, head)) + bytes(digits)


def encode_decimal(value: Decimal) -> tuple[bytes, int]:
    """Bind data and bind precision (the scale) for a DECIMAL parameter.

    More than 32 significant digits are rounded, as the server does for a literal.
    """
    if not value.is_finite():
        raise ValueError(f"{value} cannot be stored in an Informix DECIMAL")
    sign, digit_tuple, exp10 = value.as_tuple()
    assert isinstance(exp10, int)
    if exp10 > 200 or len(digit_tuple) + exp10 > 200 or exp10 < -400:
        raise ValueError(f"{value} is outside the range of an Informix DECIMAL")
    text = "".join(map(str, digit_tuple))
    if exp10 >= 0:
        whole, fraction = text + "0" * exp10, ""
    elif len(text) > -exp10:
        whole, fraction = text[:exp10], text[exp10:]
    else:
        whole, fraction = "0", "0" * (-exp10 - len(text)) + text
    scale = len(fraction)
    if len(whole) & 1:
        whole = "0" + whole
    if len(fraction) & 1:
        fraction += "0"
    pairs = whole + fraction
    digits = bytearray(int(pairs[i : i + 2]) for i in range(0, len(pairs), 2))
    exponent = len(whole) // 2
    if len(digits) > _MAX_DIGIT_BYTES:
        leading = 0
        while leading < len(digits) - 1 and digits[leading] == 0:
            leading += 1
        del digits[:leading]
        exponent -= leading
    if len(digits) > _MAX_DIGIT_BYTES:
        round_up = digits[_MAX_DIGIT_BYTES] >= 50
        del digits[_MAX_DIGIT_BYTES:]
        i = _MAX_DIGIT_BYTES - 1
        while round_up and i >= 0:
            digits[i] += 1
            round_up = digits[i] == 100
            if round_up:
                digits[i] = 0
                i -= 1
        if round_up:
            digits.insert(0, 1)
            del digits[_MAX_DIGIT_BYTES:]
            exponent += 1
    if not any(digits):
        sign = 0
    return _pack(bool(sign), exponent, digits), min(scale, 32)


# --------------------------------------------------------------------------------------
# Qualifiers: (number of digits << 8) | (first field << 4) | last field
# --------------------------------------------------------------------------------------


def qualifier(first: int, last: int, leading_width: int = 0) -> int:
    """Encode a qualifier. ``leading_width`` applies to intervals only."""
    if leading_width:
        length = last - first + leading_width
    else:
        length = last - first + (4 if first == 0 else 2)
    return (length << 8) | (first << 4) | last


def first_field(qual: int) -> int:
    return (qual >> 4) & 0xF


def last_field(qual: int) -> int:
    return qual & 0xF


def leading_width(qual: int) -> int:
    return (qual >> 8) - (qual & 0xF) + ((qual >> 4) & 0xF)


def packed_size(qual: int) -> int:
    """Bytes a DECIMAL/DATETIME/INTERVAL column with this ``collength`` occupies in a row."""
    return ((qual >> 8 & 0xFF) + (qual & 1) + 3) // 2


def qualifier_name(qual: int) -> str:
    names = {0: "year", 2: "month", 4: "day", 6: "hour", 8: "minute", 10: "second"}

    def name(code: int) -> str:
        return names.get(code) or f"fraction({code - 10})"

    return f"{name(first_field(qual))} to {name(last_field(qual))}"


def _temporal_number(data: bytes) -> tuple[bool, int] | None:
    """``(negative, value)`` with the value counted in units of 100**-3 (microseconds
    in the last six decimal digits)."""
    parts = _split(data)
    if parts is None:
        return None
    negative, exponent, digits = parts
    number = 0
    for digit in digits:
        number = number * 100 + digit
    shift = exponent - len(digits) + 3
    if shift >= 0:
        number *= 100**shift
    else:
        number //= 100**-shift
    return negative, number


def decode_datetime(data: bytes, qual: int) -> object:
    """``date``, ``time``, ``datetime`` or ``IfxDateTime`` depending on the qualifier."""
    parts = _temporal_number(data)
    if parts is None:
        return None
    number = parts[1]
    number, microsecond = divmod(number, 1_000_000)
    number, second = divmod(number, 100)
    number, minute = divmod(number, 100)
    number, hour = divmod(number, 100)
    number, day = divmod(number, 100)
    year, month = divmod(number, 100)
    first = (qual >> 4) & 0xF
    last = qual & 0xF
    if first == 0:
        if last == 4:
            return date(year, month, day)
        if last >= 4:
            return datetime(year, month, day, hour, minute, second, microsecond)
    elif first >= 6 and first <= 10:
        return time(hour, minute, second, microsecond)
    return IfxDateTime(
        first,
        last,
        year if first == 0 else None,
        month if first <= 2 <= last else None,
        day if first <= 4 <= last else None,
        hour if first <= 6 <= last else None,
        minute if first <= 8 <= last else None,
        second if first <= 10 <= last else None,
        microsecond if last > 10 else None,
    )


def decode_interval(data: bytes, qual: int) -> object:
    """``IntervalYM`` for year-month intervals, ``timedelta`` for day-time ones."""
    parts = _temporal_number(data)
    if parts is None:
        return None
    negative, number = parts
    first = (qual >> 4) & 0xF
    number, microseconds = divmod(number, 1_000_000)
    if first < 4:
        # Month is at position 100**4; what is above it is the year.
        number //= 100**4
        if first == 2:
            months = number
        else:
            years, month = divmod(number, 100)
            months = years * 12 + month
        return IntervalYM(-months if negative else months)
    # Every field has a fixed position; the leading one takes everything above the rest.
    days = hours = minutes = 0
    if first <= 4:
        number, seconds = divmod(number, 100)
        number, minutes = divmod(number, 100)
        days, hours = divmod(number, 100)
    elif first <= 6:
        number, seconds = divmod(number, 100)
        hours, minutes = divmod(number, 100)
    elif first <= 8:
        minutes, seconds = divmod(number, 100)
    else:
        seconds = number
    seconds += days * 86400 + hours * 3600 + minutes * 60
    result = timedelta(seconds=seconds, microseconds=microseconds)
    return -result if negative else result


def _temporal_bytes(
    fields: tuple[int, ...], first: int, last: int, width: int, microsecond: int
) -> bytearray:
    """Digit bytes of a temporal value.

    ``fields`` holds the values of the integer fields from ``first`` to ``last`` (the leading
    one unsplit, ``width`` digits wide).
    """
    digits = bytearray()
    if fields:
        leading = fields[0]
        for i in range((width + 1) // 2 - 1, -1, -1):
            digits.append(leading // 100**i % 100)
        digits.extend(fields[1:])
    if last > 10:
        count = last - 10
        text = f"{microsecond:06d}"[:count]
        if count & 1:
            text += "0"
        digits.extend(int(text[i : i + 2]) for i in range(0, len(text), 2))
    return digits


def _exponent(first: int, width: int) -> int:
    """Base-100 position of the decimal point: the bytes from the first field through SECOND."""
    if first > 10:
        return 0
    return (width + 1) // 2 + (10 - first) // 2


def encode_datetime(value: datetime | time | IfxDateTime, qual: int = 0) -> tuple[bytes, int]:
    """Bind data and qualifier for a DATETIME parameter."""
    if not qual:
        if isinstance(value, IfxDateTime):
            qual = qualifier(value.first, value.last)
        elif isinstance(value, datetime):
            qual = qualifier(0, 15)
        else:
            qual = qualifier(6, 15 if value.microsecond else 10)
    first = first_field(qual)
    last = last_field(qual)
    values = []
    for code, name in ((0, "year"), (2, "month"), (4, "day"), (6, "hour"), (8, "minute"), (10, "second")):
        if first <= code <= last:
            field = getattr(value, name, None)
            if field is None:
                raise ValueError(f"the value has no {name} for DATETIME {qualifier_name(qual)}")
            values.append(field)
    width = 4 if first == 0 else 2
    digits = _temporal_bytes(tuple(values), first, last, width, value.microsecond or 0)
    return _pack(False, _exponent(first, width), digits), qual


def encode_interval(value: timedelta | IntervalYM) -> tuple[bytes, int]:
    """Bind data and qualifier for an INTERVAL parameter."""
    if isinstance(value, IntervalYM):
        negative = value.months < 0
        years, months = divmod(abs(value.months), 12)
        width = max(len(str(years)), 2)
        if width > 9:
            raise ValueError(f"the interval {value} needs more than 9 year digits")
        qual = qualifier(0, 2, width)
        digits = _temporal_bytes((years, months), 0, 2, width, 0)
        # The year field is followed by the month only, but the decimal point still sits
        # after the (absent) SECOND field.
        return _pack(negative, (width + 1) // 2 + 5, digits), qual
    negative = value < timedelta(0)
    if negative:
        value = -value
    hours, seconds = divmod(value.seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    width = max(len(str(value.days)), 2)
    if width > 9:
        raise ValueError(f"the interval {value} needs more than 9 day digits")
    last = 15 if value.microseconds else 10
    qual = qualifier(4, last, width)
    digits = _temporal_bytes((value.days, hours, minutes, seconds), 4, last, width, value.microseconds)
    return _pack(negative, _exponent(4, width), digits), qual
