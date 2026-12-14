"""SQL scanning and sqlhosts."""

from __future__ import annotations

import pytest

import informix_thin as ifx
from informix_thin import sqlhosts
from informix_thin._sql import bind_named, count_placeholders, leading_words


@pytest.mark.parametrize(
    "sql,count",
    [
        ("select 1", 0),
        ("insert into t values (?, ?)", 2),
        ("select '?', \"?\", 'it''s ?' from t where a = ?", 1),
        ("select ? -- ?\n, ? /* ? */ { ? } from t", 2),
        ("insert into t values (set{?, ?}, LIST {?})", 3),
    ],
)
def test_count_placeholders(sql, count):
    assert count_placeholders(sql) == count


def test_named_parameters():
    sql, values = bind_named(
        "select :a, x::int, db:tab.c, ':no', :b_2 -- :no\n from db:t where a = :a", {"a": 1, "b_2": 2}
    )
    assert sql == "select ?, x::int, db:tab.c, ':no', ? -- :no\n from db:t where a = ?"
    assert values == [1, 2, 1]
    with pytest.raises(ifx.ProgrammingError, match=":missing"):
        bind_named("select :missing", {})
    with pytest.raises(ifx.ProgrammingError, match="mix"):
        bind_named("select ?, :a", {"a": 1})


def test_leading_words():
    assert leading_words("  -- x\n {y} BEGIN WORK") == ("begin", "work")
    assert leading_words("/* a */ create database x") == ("create", "database")
    assert leading_words("") == ()


HOSTS = """
# comment
ol_one    onsoctcp   db1.example   9088
ol_ssl    onsocssl   db2.example   sqlexec   k=1,s=4
grp       group      -             -         i=1
ol_member onsoctcp   db3.example   1526      g=grp
ol_ipc    onipcshm   db4           x
"""


def test_sqlhosts(tmp_path, monkeypatch):
    path = tmp_path / "sqlhosts"
    path.write_text(HOSTS)
    assert sqlhosts.resolve("ol_one", path) == sqlhosts.Endpoint("db1.example", 9088)
    monkeypatch.setattr(sqlhosts, "_service_port", lambda service: int(service) if service.isdigit() else 1)
    assert sqlhosts.resolve("OL_SSL", path) == sqlhosts.Endpoint("db2.example", 1, ssl=True, pam=True)
    assert sqlhosts.resolve("grp", path) == sqlhosts.Endpoint("db3.example", 1526, group=True)
    for name, code in (("ol_ipc", -25563), ("nothing", -25555)):
        with pytest.raises(ifx.OperationalError) as info:
            sqlhosts.resolve(name, path)
        assert info.value.sqlcode == code
