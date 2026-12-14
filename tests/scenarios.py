"""Short scripts that are recorded against a real server (tools/record_exchanges.py) and
replayed without one (tests/test_replay.py). Each returns plain values to compare."""

from __future__ import annotations

import io
from decimal import Decimal

import informix_thin as ifx


def select(conn: ifx.Connection) -> list:
    cur = conn.cursor()
    cur.execute("select tabid, tabname, owner, ncols from systables where tabid <= ? order by 1", (4,))
    return [[d.name for d in cur.description], cur.fetchall()]


def several_fetches(conn: ifx.Connection) -> list:
    conn.fetch_buffer_size = 4096
    cur = conn.cursor()
    cur.execute("select colno, colname from syscolumns where tabid <= 8 order by tabid, colno")
    return cur.fetchall()


def write(conn: ifx.Connection) -> list:
    cur = conn.cursor()
    cur.execute("create temp table t_r (a serial, b varchar(20), c decimal(8,2)) with no log")
    cur.execute("insert into t_r (b, c) values (?, ?)", ("one", Decimal("1.25")))
    found = [cur.rowcount, cur.lastrowid]
    cur.executemany("insert into t_r (b, c) values (?, ?)", [(None, None), ("two", Decimal("-3"))])
    found.append(cur.rowcount)
    cur.execute("select a, b, c from t_r order by a")
    found.append(cur.fetchall())
    conn.commit()
    return found


def errors(conn: ifx.Connection) -> list:
    cur = conn.cursor()
    found = []
    try:
        cur.execute("select * from no_such_table")
    except ifx.ProgrammingError as exc:
        found.append([exc.sqlcode, str(exc)])
    cur.execute("select tabid from systables where tabid = 1")
    found.append(cur.fetchall())
    return found


def large_object(conn: ifx.Connection) -> list:
    cur = conn.cursor()
    cur.execute("create temp table t_b (a int, t text) with no log")
    cur.execute("insert into t_b values (1, ?)", (ifx.Text("abc\n" * 600),))
    cur.execute("select a, t from t_b")
    return cur.fetchall()


def load_and_unload(conn: ifx.Connection) -> list:
    cur = conn.cursor()
    cur.execute("create temp table t_u (a int, b varchar(20), c date) with no log")
    cur.execute("create unique index i_u on t_u (a)")
    batches: list = []
    text = "1|one|12/31/2008|\n2|\\ ||\n3||01/02/2009|\n"
    found: list = [conn.load("t_u", io.StringIO(text), batch_size=2, on_batch=batches.append), batches]
    for bad in ("4|x||\n3|y||\n5|z||\n", "6|x||\nseven|y||\n"):
        try:
            conn.load("t_u", io.StringIO(bad), ["a", "b", "c"])
        except ifx.LoadError as exc:
            if exc.connection_unusable:
                raise
            found.append([exc.row, exc.column, exc.text, exc.sqlcode, exc.isamcode, str(exc)])
    output = io.StringIO()
    found.append(conn.unload("select * from t_u where a > ? order by a", output, (0,)))
    found.append(output.getvalue())
    conn.commit()
    return found


SCENARIOS = {f.__name__: f for f in (select, several_fetches, write, errors, large_object, load_and_unload)}
