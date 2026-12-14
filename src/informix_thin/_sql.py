"""Just enough SQL scanning: placeholders and the leading keywords."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .errors import ProgrammingError

# Comments and quoted text are skipped whole. "{...}" is a comment in Informix, except right
# after SET/LIST/MULTISET, where it holds the members of a collection.
_TOKENS = re.compile(
    r"""
      (?P<string>'(?:[^']|'')*'?|"(?:[^"]|"")*"?)
    | (?P<line>--[^\n]*)
    | (?P<block>/\*.*?(?:\*/|\Z))
    | (?P<collection>\b(?:set|list|multiset)\s*\{)
    | (?P<brace>\{[^}]*\}?)
    | (?P<cast>::)
    | (?P<qmark>\?)
    | (?P<named>(?<![\w$]):[^\W\d]\w*)
    """,
    re.VERBOSE | re.DOTALL | re.IGNORECASE,
)

_WORD = re.compile(r"[A-Za-z_]+")


def count_placeholders(sql: str) -> int:
    """The number of ``?`` placeholders outside strings and comments."""
    if "?" not in sql:
        return 0
    return sum(1 for match in _TOKENS.finditer(sql) if match.lastgroup == "qmark")


def bind_named(sql: str, params: Mapping[str, Any]) -> tuple[str, list[Any]]:
    """Rewrite ``:name`` placeholders to ``?`` and put the values in the same order.

    Only used when the parameters are a mapping; otherwise the SQL text is not touched.
    """
    pieces: list[str] = []
    values: list[Any] = []
    copied = 0
    for match in _TOKENS.finditer(sql):
        if match.lastgroup == "qmark":
            raise ProgrammingError("do not mix '?' placeholders with a mapping of parameters")
        if match.lastgroup != "named":
            continue
        name = match.group()[1:]
        try:
            values.append(params[name])
        except KeyError:
            raise ProgrammingError(f"no value was given for the parameter :{name}") from None
        pieces.append(sql[copied : match.start()])
        pieces.append("?")
        copied = match.end()
    pieces.append(sql[copied:])
    return "".join(pieces), values


def leading_words(sql: str, count: int = 2) -> tuple[str, ...]:
    """The first words of a statement, lower case, comments skipped."""
    pos = 0
    words: list[str] = []
    while len(words) < count:
        while pos < len(sql) and sql[pos].isspace():
            pos += 1
        match = _TOKENS.match(sql, pos)
        if match and match.lastgroup in ("line", "block", "brace"):
            pos = match.end()
            continue
        word = _WORD.match(sql, pos)
        if not word:
            break
        words.append(word.group().lower())
        pos = word.end()
    return tuple(words)
