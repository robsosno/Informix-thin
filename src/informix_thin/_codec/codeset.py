"""Informix locale names to Python codec names."""

from __future__ import annotations

import codecs

DEFAULT_ENCODING = "iso8859-1"

# Keys are the code set part of a locale, lower case, letters and digits only. The numbers
# are the GLS code set ids the server reports in sysdbslocale (for example "en_US.819").
_CODESETS = {
    "88591": "iso8859-1",
    "819": "iso8859-1",
    "cp819": "iso8859-1",
    "iso88591": "iso8859-1",
    "latin1": "iso8859-1",
    "8859": "iso8859-1",
    "iso8859": "iso8859-1",
    "88592": "iso8859-2",
    "912": "iso8859-2",
    "iso88592": "iso8859-2",
    "latin2": "iso8859-2",
    "88593": "iso8859-3",
    "latin3": "iso8859-3",
    "88594": "iso8859-4",
    "latin4": "iso8859-4",
    "88595": "iso8859-5",
    "915": "iso8859-5",
    "cyrillic": "iso8859-5",
    "88596": "iso8859-6",
    "1089": "iso8859-6",
    "arabic": "iso8859-6",
    "88597": "iso8859-7",
    "813": "iso8859-7",
    "greek": "iso8859-7",
    "88598": "iso8859-8",
    "916": "iso8859-8",
    "hebrew": "iso8859-8",
    "88599": "iso8859-9",
    "920": "iso8859-9",
    "latin5": "iso8859-9",
    "885913": "iso8859-13",
    "latin7": "iso8859-13",
    "885915": "iso8859-15",
    "923": "iso8859-15",
    "latin9": "iso8859-15",
    "utf8": "utf-8",
    "utf": "utf-8",
    "unicode": "utf-8",
    "57372": "utf-8",
    "ascii": "ascii",
    "usascii": "ascii",
    "646": "ascii",
    "sjis": "cp932",
    "shiftjis": "cp932",
    "cp943": "cp932",
    "cp932": "cp932",
    "big5": "cp950",
    "cp950": "cp950",
    "gb": "gbk",
    "gb2312": "gbk",
    "cp936": "gbk",
    "gbk": "gbk",
    "gb18030": "gb18030",
    "5488": "gb18030",
    "gb180302000": "gb18030",
    "ksc": "cp949",
    "ksc5601": "cp949",
    "cp949": "cp949",
    "euckr": "cp949",
}

_WINDOWS_PAGES = ("1250", "1251", "1252", "1253", "1254", "1255", "1256", "1257", "1258")


def codeset_name(locale: str | None) -> str:
    """The normalized code set part of a locale such as ``pl_PL.8859-2@dict``."""
    if not locale:
        return ""
    text = locale.strip()
    text = text.split("@", 1)[0]
    text = text.rsplit(".", 1)[-1]
    return "".join(c for c in text.lower() if c.isalnum())


def encoding_for(locale: str | None) -> str | None:
    """The Python codec for an Informix locale, or ``None`` when it is not known."""
    key = codeset_name(locale)
    if not key:
        return None
    name = _CODESETS.get(key)
    if name is not None:
        return name
    for page in _WINDOWS_PAGES:
        if key in (page, "cp" + page, "windows" + page, "win" + page, "mscp" + page):
            return "cp" + page
    try:
        return codecs.lookup(key).name
    except LookupError:
        return None
