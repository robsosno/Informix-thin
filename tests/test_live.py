"""Tests against a real Informix server."""

from __future__ import annotations

import datetime as dt
import gc
import io
import pickle
import threading
import time
import tracemalloc
from decimal import Decimal

import pytest

import informix_thin as ifx

pytestmark = pytest.mark.live

# --------------------------------------------------------------------------- login


def test_wrong_password_is_951_and_does_not_hang(server):
    arguments = {**server, "password": server["password"] + "x"}
    started = time.monotonic()
    with pytest.raises(ifx.OperationalError) as info:
        ifx.connect(**arguments, database="sysmaster", login_timeout=20)
    assert info.value.sqlcode in (-951, -952, -79885)
    assert time.monotonic() - started < 20


def test_unknown_database(server, databases):
    with pytest.raises(ifx.Error) as info:
        ifx.connect(**server, database="ifxthin_missing", discover_locale=False)
    assert info.value.sqlcode == -329


def test_connect_without_database(server):
    with ifx.connect(**server) as connection:
        assert connection.server_version


def test_password_is_not_in_the_trace(server, tmp_path):
    trace = tmp_path / "wire.trace"
    with ifx.connect(**server, database="sysmaster", trace=str(trace)) as connection:
        connection.ping()
    dumped = b"".join(
        bytes.fromhex(line[10:57])
        for line in trace.read_text(encoding="utf-8").splitlines()
        if line.startswith("  ")
    )
    assert b"systables" in dumped
    assert server["password"].encode() not in dumped


# --------------------------------------------------------------------------- values

VALUES = [
    ("smallint", [1, -32767, 32767, 0, None]),
    ("integer", [1, -2147483647, 2147483647, 0, None]),
    ("int8", [1, -9223372036854775807, 9223372036854775807, 0, None]),
    ("bigint", [1, -9223372036854775807, 9223372036854775807, 0, None]),
    ("float", [0.0, -1.5, 1e300, None]),
    ("smallfloat", [0.0, -1.5, 3.5, None]),
    (
        "decimal(32,6)",
        [
            Decimal("0.000000"),
            Decimal("12345678901234567890123456.123456"),
            Decimal("-0.000001"),
            Decimal("100.000000"),
            Decimal("-99999999999999999999999999.999999"),
            None,
        ],
    ),
    ("decimal(10,3)", [Decimal("1.500"), Decimal("-1234567.891"), Decimal("0.001"), None]),
    ("decimal(16)", [Decimal("1E+40"), Decimal("-1.5E-40"), Decimal("3.14159"), Decimal("100"), None]),
    ("money(12,2)", [Decimal("0.00"), Decimal("-12.30"), Decimal("9999999999.99"), None]),
    ("char(10)", ["abc       ", "          ", "zażółć"[:2] + "        ", None]),
    ("varchar(100)", ["", "a", "x" * 100, "  spaced  ", None]),
    ("nchar(5)", ["ab   ", None]),
    ("nvarchar(20)", ["héllo", None]),
    ("lvarchar(5000)", ["", "y" * 4000, "é" * 10, None]),
    ("boolean", [True, False, None]),
    ("date", [dt.date(2026, 12, 13), dt.date(1, 1, 1), dt.date(9999, 12, 31), dt.date(1899, 12, 31), None]),
    (
        "datetime year to fraction(5)",
        [dt.datetime(2026, 12, 13, 23, 59, 58, 123450), dt.datetime(1, 1, 1), None],
    ),
    ("datetime year to second", [dt.datetime(2026, 1, 2, 3, 4, 5), None]),
    ("datetime year to minute", [dt.datetime(2026, 1, 2, 3, 4), None]),
    ("datetime year to day", [dt.date(2026, 2, 28), None]),
    ("datetime hour to second", [dt.time(0, 0, 0), dt.time(23, 59, 59), None]),
    ("datetime hour to fraction(3)", [dt.time(12, 30, 15, 123000), None]),
    ("datetime minute to second", [dt.time(0, 30, 45), None]),
    ("datetime month to day", [ifx.IfxDateTime(2, 4, month=2, day=29), None]),
    (
        "interval day(9) to fraction(5)",
        [
            dt.timedelta(),
            dt.timedelta(days=123456, hours=23, minutes=59, seconds=59, microseconds=999990),
            dt.timedelta(days=-3, seconds=-30),
            dt.timedelta(microseconds=-10),
            None,
        ],
    ),
    ("interval hour(5) to minute", [dt.timedelta(hours=99999, minutes=59), dt.timedelta(minutes=-1), None]),
    (
        "interval year(9) to month",
        [ifx.IntervalYM(0), ifx.IntervalYM(-14), ifx.IntervalYM.of(12345, 6), None],
    ),
    ("interval month(4) to month", [ifx.IntervalYM(1234), None]),
    ("byte", [b"", b"\x00\x01\x02" * 2000, None]),
    ("json", ['{"a":1,"b":"x"}', None]),
]


def _wrap(column_type: str, value):
    if column_type == "json":
        return ifx.Json(value)
    return value


@pytest.mark.parametrize("column_type,values", VALUES, ids=[v[0] for v in VALUES])
def test_round_trip(cur, column_type, values):
    cur.execute(f"create temp table t_value (n serial, v {column_type}) with no log")
    for value in values:
        cur.execute("insert into t_value (v) values (?)", (_wrap(column_type, value),))
        assert cur.rowcount == 1
    cur.execute("select v from t_value order by n")
    assert [row[0] for row in cur.fetchall()] == values


def test_text_and_byte_wrappers(cur):
    cur.execute("create temp table t_text (n serial, v text, b byte) with no log")
    big = "line\n" * 20000
    cur.execute("insert into t_text (v, b) values (?, ?)", (ifx.Text(big), ifx.Byte(b"z" * 100000)))
    cur.execute("insert into t_text (v, b) values (?, ?)", (ifx.Text(""), None))
    cur.execute("insert into t_text (v, b) values (?, ?)", (ifx.Text(None), ifx.Byte(None)))
    cur.execute("select v, b from t_text order by n")
    assert cur.fetchall() == [(big, b"z" * 100000), ("", None), (None, None)]


def test_long_string_goes_to_a_text_column(cur):
    cur.execute("create temp table t_long (v text) with no log")
    cur.execute("insert into t_long values (?)", ("q" * 40000,))
    cur.execute("select v from t_long")
    assert cur.fetchone() == ("q" * 40000,)


def test_clob_and_blob(conn, cur):
    cur.execute("create table t_lob (n serial, c clob, b blob) put c in (sbspace), b in (sbspace)")
    data = bytes(range(256)) * 500
    cur.execute("insert into t_lob (c, b) values (?, ?)", (ifx.Clob("tekst " * 10000), ifx.Blob(data)))
    cur.execute("insert into t_lob (c, b) values (?, ?)", (ifx.Clob(""), ifx.Blob(None)))
    cur.execute("select c, b from t_lob order by n")
    assert cur.fetchall() == [("tekst " * 10000, data), ("", None)]
    conn.rollback()


def test_many_rows_over_several_buffers(conn):
    conn.fetch_buffer_size = 4096
    cur = conn.cursor()
    cur.execute("create temp table t_many (i int, s varchar(50), d decimal(12,2)) with no log")
    rows = [(i, f"row {i}" if i % 7 else None, Decimal(i) / 100) for i in range(5000)]
    cur.executemany("insert into t_many values (?, ?, ?)", rows)
    assert cur.rowcount == 5000
    cur.execute("select i, s, d from t_many order by i")
    assert cur.fetchall() == rows
    cur.execute("select count(*) from t_many")
    assert cur.fetchone() == (Decimal(5000),) or cur.rownumber == 1


def test_large_rows(cur):
    cur.execute("create temp table t_wide (a lvarchar(20000), b lvarchar(20000)) with no log")
    cur.execute("insert into t_wide values (?, ?)", ("a" * 20000, "b" * 20000))
    cur.execute("insert into t_wide values (?, ?)", ("c" * 20000, None))
    cur.execute("select a, b from t_wide order by a")
    assert cur.fetchall() == [("a" * 20000, "b" * 20000), ("c" * 20000, None)]


def test_value_that_cannot_be_encoded_sends_nothing(cur):
    cur.execute("create temp table t_enc (v varchar(20)) with no log")
    with pytest.raises(ifx.DataError):
        cur.execute("insert into t_enc values (?)", ("中",))
    cur.execute("insert into t_enc values (?)", ("ok",))


# --------------------------------------------------------------------------- statements


def test_description_and_type_objects(cur):
    cur.execute("create temp table t_d (a serial not null, b decimal(10,2), c varchar(30), d date)")
    cur.execute("select a, b, c, d from t_d")
    a, b, c, d = cur.description
    assert (a.name, a.null_ok, a.type_code == ifx.NUMBER) == ("a", False, True)
    assert (b.precision, b.scale, b.type_name) == (10, 2, "decimal")
    assert c.type_code == ifx.STRING and c.type_code != ifx.NUMBER
    assert d.type_code == ifx.DATETIME
    assert cur.fetchall() == []
    assert len(a) == 7
    assert pickle.loads(pickle.dumps(a)).type_name == "serial"


def test_named_parameters(cur):
    cur.execute(
        "select :a::varchar(5), :b::int, :a::varchar(5) "
        "from systables where tabid = 1 -- :not_me\n and 'x:y' = 'x:y'",
        {"a": "A", "b": "7"},
    )
    assert cur.fetchone() == ("A", 7, "A")


def test_row_factories_and_iteration(conn):
    cur = conn.cursor(row_factory=ifx.dict_row)
    cur.execute("select tabid, tabname from systables where tabid <= 2 order by 1")
    assert list(cur) == [{"tabid": 1, "tabname": "systables"}, {"tabid": 2, "tabname": "syscolumns"}]
    cur = conn.cursor(row_factory=ifx.namedtuple_row)
    cur.execute("select tabid from systables where tabid = 1")
    assert cur.fetchone().tabid == 1
    assert cur.fetchone() is None


def test_two_cursors_at_once(conn):
    first, second = conn.cursor(), conn.cursor()
    conn.fetch_buffer_size = 4096
    first.execute("select tabid from systables order by 1")
    second.execute("select tabid from systables order by 1")
    a = first.fetchmany(10)
    b = second.fetchmany(10)
    assert a == b
    assert first.fetchall() == second.fetchall()


def test_same_statement_in_two_cursors(conn):
    sql = "select tabid from systables where tabid < ? order by 1"
    one, two = conn.cursor(), conn.cursor()
    one.execute(sql, (5,))
    two.execute(sql, (3,))
    assert one.fetchall() == [(1,), (2,), (3,), (4,)]
    assert two.fetchall() == [(1,), (2,)]
    one.execute(sql, (2,))
    assert one.fetchall() == [(1,)]


def test_sql_errors_keep_the_connection(cur):
    with pytest.raises(ifx.ProgrammingError) as info:
        cur.execute("select * from no_such_table")
    assert info.value.sqlcode == -206 and "no_such_table" in str(info.value)
    with pytest.raises(ifx.ProgrammingError) as info:
        cur.execute("selec 1")
    assert info.value.sqlcode == -201
    with pytest.raises(ifx.ProgrammingError):
        cur.fetchone()
    cur.execute("select count(*) from systables where tabid = 1")
    assert cur.fetchone()[0] == 1


def test_integrity_errors(conn, cur):
    cur.execute("create temp table t_u (a int primary key, b int not null) with no log")
    cur.execute("insert into t_u values (1, 1)")
    with pytest.raises(ifx.IntegrityError) as info:
        cur.execute("insert into t_u values (1, 1)")
    assert info.value.sqlcode in (-239, -268)
    with pytest.raises(ifx.IntegrityError):
        cur.execute("insert into t_u values (2, ?)", (None,))
    copy = pickle.loads(pickle.dumps(info.value))
    assert (type(copy), copy.sqlcode, copy.isamcode, str(copy)) == (
        ifx.IntegrityError,
        info.value.sqlcode,
        info.value.isamcode,
        str(info.value),
    )
    cur.execute("select count(*) from t_u")
    assert cur.fetchone()[0] == 1


def test_error_during_fetch(cur):
    cur.execute("create temp table t_z (a int) with no log")
    cur.executemany("insert into t_z values (?)", [(i,) for i in range(5, -1, -1)])
    with pytest.raises(ifx.DataError) as info:
        cur.execute("select 10 / a from t_z")
        cur.fetchall()
    assert info.value.sqlcode == -1202
    cur.execute("select count(*) from t_z")
    assert cur.fetchone()[0] == 6


def test_executemany(cur):
    cur.execute("create temp table t_e (a int, b int8) with no log")
    cur.executemany("insert into t_e values (?, ?)", [])
    assert cur.rowcount == 0
    cur.executemany("insert into t_e values (?, ?)", [(None, None), (1, 1), (2, 10**15), (3, 2)])
    assert cur.rowcount == 4
    cur.execute("select a, b from t_e order by a")
    assert cur.fetchall() == [(None, None), (1, 1), (2, 10**15), (3, 2)]
    cur.executemany("update t_e set b = ? where a >= ?", [(0, 1), (5, 3)])
    assert cur.rowcount == 4
    cur.execute("delete from t_e")
    assert cur.rowcount == 4


def test_executemany_reports_the_failing_row(cur):
    cur.execute("create temp table t_f (a int primary key) with no log")
    with pytest.raises(ifx.IntegrityError) as info:
        cur.executemany("insert into t_f values (?)", [(1,), (2,), (2,), (3,)])
    assert info.value.row_index == 2
    cur.execute("select count(*) from t_f")
    assert cur.fetchone()[0] == 2


def test_executemany_large_batch(cur):
    cur.execute("create temp table t_big (a int, s lvarchar(200)) with no log")
    cur.executemany("insert into t_big values (?, ?)", [(i, "x" * 150) for i in range(3000)])
    assert cur.rowcount == 3000


def test_lastrowid(cur):
    cur.execute("create temp table t_s (a serial, b int) with no log")
    cur.execute("insert into t_s (b) values (1)")
    assert cur.lastrowid == 1
    cur.execute("insert into t_s (a, b) values (100, 1)")
    cur.execute("insert into t_s (b) values (1)")
    assert cur.lastrowid == 101
    cur.execute("update t_s set b = 2")
    assert cur.lastrowid is None and cur.rowcount == 3
    cur.execute("create temp table t_s8 (a serial8, b int) with no log")
    cur.execute("insert into t_s8 (a, b) values (5000000000, 1)")
    cur.execute("insert into t_s8 (b) values (1)")
    assert cur.lastrowid == 5000000001
    cur.execute("create temp table t_bs (a bigserial, b int) with no log")
    cur.execute("insert into t_bs (a, b) values (6000000000, 1)")
    cur.execute("insert into t_bs (b) values (1)")
    assert cur.lastrowid == 6000000001


def test_stored_procedure(conn, cur):
    cur.execute(
        "create procedure p_two(x int) returning int, varchar(20); "
        "return x, 'one' with resume; return x + 1, 'two'; end procedure"
    )
    cur.callproc("p_two", (5,))
    assert cur.fetchall() == [(5, "one"), (6, "two")]
    conn.rollback()


def test_table_change_under_a_prepared_statement(conn, cur):
    cur.execute("create table t_alter (a int)")
    cur.execute("insert into t_alter values (1)")
    conn.commit()
    sql = "select * from t_alter"
    cur.execute(sql)
    assert cur.fetchall() == [(1,)]
    conn.commit()
    with conn.cursor() as other:
        other.execute("select 1 from systables where tabid = 1")
    with ifx.connect(**_arguments_of(conn), database="ifxthin_log", autocommit=True) as second:
        second.cursor().execute("alter table t_alter add b int default 7")
    cur.execute(sql)
    assert cur.fetchall() == [(1, 7)] or cur.fetchall() == [(1, None)]
    conn.commit()
    cur.execute("drop table t_alter")
    conn.commit()


def _arguments_of(conn) -> dict:
    from livesettings import connect_arguments

    return connect_arguments()


# --------------------------------------------------------------------------- transactions


@pytest.fixture
def table(server, databases):
    with ifx.connect(**server, database="ifxthin_log", autocommit=True) as admin:
        admin.cursor().execute("create table t_tx (a int)")
    yield "t_tx"
    with ifx.connect(**server, database="ifxthin_log", autocommit=True) as admin:
        admin.cursor().execute("drop table t_tx")


def _count(server, database="ifxthin_log") -> int:
    with ifx.connect(**server, database=database, autocommit=True) as connection:
        cursor = connection.cursor()
        cursor.execute("set isolation to dirty read")
        cursor.execute("select count(*) from t_tx")
        return int(cursor.fetchone()[0])


def test_commit_and_rollback(server, table, conn, cur):
    cur.execute("insert into t_tx values (1)")
    assert conn.in_transaction
    conn.rollback()
    assert not conn.in_transaction
    assert _count(server) == 0
    cur.execute("insert into t_tx values (1)")
    conn.commit()
    assert _count(server) == 1


def test_with_block_does_not_commit(server, table):
    with ifx.connect(**server, database="ifxthin_log") as connection:
        connection.cursor().execute("insert into t_tx values (1)")
    assert _count(server) == 0
    with pytest.raises(RuntimeError), ifx.connect(**server, database="ifxthin_log") as connection:
        connection.cursor().execute("insert into t_tx values (1)")
        raise RuntimeError("boom")
    assert _count(server) == 0
    with ifx.connect(**server, database="ifxthin_log") as connection:
        connection.cursor().execute("insert into t_tx values (1)")
        connection.commit()
    assert _count(server) == 1


def test_autocommit(server, table):
    with ifx.connect(**server, database="ifxthin_log", autocommit=True) as connection:
        cursor = connection.cursor()
        cursor.execute("insert into t_tx values (1)")
        assert not connection.in_transaction
        assert _count(server) == 1
        cursor.execute("begin work")
        cursor.execute("insert into t_tx values (2)")
        with pytest.raises(ifx.ProgrammingError):
            connection.autocommit = False
        connection.rollback()
        assert _count(server) == 1
        connection.autocommit = False
        cursor.execute("insert into t_tx values (3)")
        with pytest.raises(ifx.ProgrammingError):
            connection.autocommit = True
        connection.commit()
        assert _count(server) == 2


def test_commit_closes_an_open_result(server, table, conn):
    conn.fetch_buffer_size = 4096
    cur = conn.cursor()
    cur.execute("create temp table t_c (a lvarchar(100)) with no log")
    cur.executemany("insert into t_c values (?)", [("x" * 90,)] * 500)
    cur.execute("select a from t_c")
    assert cur.fetchone()
    conn.commit()
    with pytest.raises(ifx.ProgrammingError, match="commit or rollback"):
        cur.fetchall()
    cur.execute("select a from t_c", hold=True)
    assert cur.fetchone()
    conn.commit()
    assert len(cur.fetchall()) == 499


def test_database_without_logging(server, databases):
    with ifx.connect(**server, database="ifxthin_nolog") as connection:
        cursor = connection.cursor()
        cursor.execute("create temp table t_n (a int)")
        cursor.execute("insert into t_n values (1)")
        assert not connection.in_transaction
        connection.commit()
        connection.rollback()
        with pytest.raises(ifx.ProgrammingError):
            cursor.execute("select * from missing")
        cursor.execute("select count(*) from t_n")
        assert cursor.fetchone()[0] == 1


@pytest.mark.parametrize("autocommit", [False, True])
def test_ansi_database(server, databases, autocommit):
    name = f"t_a{int(autocommit)}"
    with ifx.connect(**server, database="ifxthin_ansi", autocommit=autocommit) as connection:
        cursor = connection.cursor()
        cursor.execute(f"create table {name} (a int)")
        connection.commit()
        cursor.execute(f"insert into {name} values (1)")
        cursor.execute(f"select count(*) from {name}")
        assert cursor.fetchone()[0] == 1
        connection.rollback()
    with ifx.connect(**server, database="ifxthin_ansi") as connection:
        cursor = connection.cursor()
        cursor.execute(f"select count(*) from {name}")
        assert cursor.fetchone()[0] == (1 if autocommit else 0)


# --------------------------------------------------------------------------- resilience


_SLOW = "select count(*) from syscolumns a, syscolumns b, syscolumns c, syscolumns d"


def test_statement_timeout(server, databases):
    with ifx.connect(**server, database="ifxthin_log", timeout=2) as connection:
        cursor = connection.cursor()
        started = time.monotonic()
        with pytest.raises(ifx.QueryTimeoutError):
            cursor.execute(_SLOW)
        assert time.monotonic() - started < 12
        assert not connection.usable


def test_cancel_from_another_thread(server, databases):
    with ifx.connect(**server, database="ifxthin_log") as connection:
        cursor = connection.cursor()
        timer = threading.Timer(1.0, connection.cancel)
        timer.start()
        with pytest.raises(ifx.OperationalError) as info:
            cursor.execute(_SLOW)
        assert info.value.sqlcode == -213
        timer.join()
        cursor.execute("select count(*) from systables where tabid = 1")
        assert cursor.fetchone()[0] == 1


def test_pool(server, databases):
    with ifx.ConnectionPool(max_size=2, timeout=0.5, database="ifxthin_log", **server) as pool:
        with pool.connection() as first:
            first.cursor().execute("create temp table t_p (a int)")
            with pool.connection() as second:
                assert second is not first
                with pytest.raises(ifx.PoolTimeoutError):
                    pool.acquire()
        assert pool.idle == 2
        with pool.connection() as again:
            assert not again.in_transaction
            with pytest.raises(ifx.ProgrammingError):
                again.cursor().execute("select * from no_such_table")
        assert pool.size == 2
        with pool.connection() as broken:
            broken._transport.sock.close()
        assert pool.size == 1
        with pool.connection() as fresh:
            fresh.ping()
    assert pool.size == 0


def test_threads_share_a_connection(conn):
    errors: list = []

    def work(number: int) -> None:
        try:
            cursor = conn.cursor()
            for _ in range(20):
                cursor.execute("select ?::int from systables where tabid = 1", (number,))
                assert cursor.fetchone() == (number,)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors


# --------------------------------------------------------------------------- conversions and edges


def test_utf8_database_is_recognized(server, databases):
    text = "Zażółć gęślą jaźń € \u4e2d"
    with ifx.connect(**server, database="ifxthin_utf8") as connection:
        assert connection.encoding == "utf-8"
        cursor = connection.cursor()
        cursor.execute("create temp table t_8 (v varchar(100), c char(60), t text) with no log")
        cursor.execute("insert into t_8 values (?, ?, ?)", (text, "ąę", ifx.Text(text)))
        cursor.execute("select v, c, t from t_8 where v = ?", (text,))
        value, padded, long_text = cursor.fetchone()
        assert (value, padded.rstrip(), long_text) == (text, "ąę", text)


@pytest.mark.parametrize(
    "column_type,sent,expected",
    [
        ("date", dt.datetime(2026, 5, 6), dt.date(2026, 5, 6)),
        ("datetime year to second", dt.date(2026, 5, 6), dt.datetime(2026, 5, 6)),
        ("datetime hour to minute", dt.time(10, 20), dt.time(10, 20)),
        ("float", Decimal("1.5"), 1.5),
        ("float", 3, 3.0),
        ("decimal(10,2)", 2.5, Decimal("2.50")),
        ("decimal(10,2)", 7, Decimal("7.00")),
        ("decimal(20)", 2**62, Decimal(2**62)),
        ("integer", "42", 42),
        ("char(3)", 7, "7  "),
        ("lvarchar(100)", ifx.LVarchar("lv"), "lv"),
    ],
)
def test_server_side_conversions(cur, column_type, sent, expected):
    cur.execute(f"create temp table t_conv (v {column_type}) with no log")
    cur.execute("insert into t_conv values (?)", (sent,))
    cur.execute("select v from t_conv")
    assert cur.fetchone() == (expected,)


def test_bson(cur):
    cur.execute("create temp table t_bson (v bson) with no log")
    cur.execute("insert into t_bson values (?)", (ifx.Bson({"a": 1, "b": ["x", True, None, 2.5]}),))
    cur.execute("select v from t_bson")
    assert cur.fetchone() == ('{"a":1,"b":["x",true,null,2.5]}',)


@pytest.mark.parametrize("cache_size", [0, 1])
def test_statements_are_released(server, databases, cache_size):
    with ifx.connect(**server, database="ifxthin_log", statement_cache_size=cache_size) as connection:
        for i in range(30):
            cursor = connection.cursor()
            cursor.execute(f"select {i} from systables where tabid = 1")
            assert cursor.fetchone() == (i,)
        # Cursors dropped without close() are freed with a later request.
        leftovers = [connection.cursor() for _ in range(5)]
        for i, cursor in enumerate(leftovers):
            cursor.execute(f"select first {i + 1} colname from syscolumns")
        del leftovers, cursor
        gc.collect()
        check = connection.cursor()
        check.execute("select count(*) from systables where tabid = 1")
        assert check.fetchone()[0] == 1


def test_client_files_are_refused(conn, cur):
    cur.execute("create temp table t_file (v text) with no log")
    with pytest.raises(ifx.Error):
        cur.execute("select lotofile(filetoblob('nothing.bin', 'client'), 'x', 'client') from systables")
        cur.fetchall()
    cur.execute("select count(*) from systables where tabid = 1")
    assert cur.fetchone()[0] == 1


def test_unsupported_row_type_is_a_clear_error(cur):
    cur.execute("create temp table t_row (r row(a int, b varchar(5))) with no log")
    cur.execute("insert into t_row values (row(1, 'x'))")
    with pytest.raises(ifx.NotSupportedError, match="lvarchar"):
        cur.execute("select r from t_row")
        cur.fetchall()
    cur.execute("select r::lvarchar from t_row")
    assert cur.fetchone()[0].startswith("ROW(1")


def test_out_parameters_are_a_clear_error(conn, cur):
    cur.execute("create procedure p_out(out x int) returning int; let x = 1; return 2; end procedure")
    with pytest.raises(ifx.NotSupportedError, match="OUT"):
        cur.execute("execute procedure p_out(?)", (1,))
    conn.rollback()


def test_trim_char(server, databases):
    with ifx.connect(**server, database="ifxthin_log", trim_char=True) as connection:
        cursor = connection.cursor()
        cursor.execute("select owner from systables where tabid = 1")
        assert cursor.fetchone() == ("informix",)


def test_memory_does_not_grow(conn):
    cur = conn.cursor()

    def round_() -> None:
        cur.execute("select tabname, tabid, created from systables where tabid < ?", (50,))
        cur.fetchall()
        with pytest.raises(ifx.ProgrammingError):
            cur.execute("select * from missing_table")

    for _ in range(50):
        round_()
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    for _ in range(200):
        round_()
    gc.collect()
    after = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    assert after - before < 300_000


# --------------------------------------------------------------------------- LOAD and UNLOAD

UNL_COLUMNS = {
    "c": ("char(10)", ["abc       ", "a|b\\c     ", "          "]),
    "vc": ("varchar(50,5)", ["", "  spaced  ", "two\nlines|\\"]),
    "nc": ("nchar(5)", ["ab   ", "x    ", "     "]),
    "lv": ("lvarchar(3000)", ["", "y" * 3000, "cr\r\nlf"]),
    "si": ("smallint", [32767, -32767, 0]),
    "i": ("integer", [2147483647, -2147483647, 0]),
    "i8": ("int8", [9223372036854775807, -9223372036854775807, 0]),
    "bi": ("bigint", [9223372036854775807, -9223372036854775807, 0]),
    "d": ("decimal(32,6)", [Decimal("12345678901234567890123456.123456"), Decimal("-0.000001"), Decimal(0)]),
    "df": ("decimal(16)", [Decimal("1E+40"), Decimal("-1.5E-40"), Decimal("100")]),
    "m": ("money(12,2)", [Decimal("9999999999.99"), Decimal("-12.30"), Decimal("0.00")]),
    "f": ("float", [0.1, -1e300, 0.0]),
    "sf": ("smallfloat", [0.5, -3.25, 0.10000000149011612]),
    "b": ("boolean", [True, False, True]),
    "da": ("date", [dt.date(2026, 12, 14), dt.date(1, 1, 1), dt.date(9999, 12, 31)]),
    "y5": ("datetime year to fraction(5)", [dt.datetime(2026, 12, 14, 23, 59, 58, 123450)] * 3),
    "ym": ("datetime year to month", [ifx.IfxDateTime(0, 2, year=2026, month=12)] * 3),
    "md": ("datetime month to day", [ifx.IfxDateTime(2, 4, month=2, day=29)] * 3),
    "hm": ("datetime hour to minute", [dt.time(7, 5), dt.time(0, 0), dt.time(23, 59)]),
    "ms": ("datetime minute to fraction(1)", [dt.time(0, 30, 45, 500000)] * 3),
    "ff": ("datetime fraction to fraction(3)", [ifx.IfxDateTime(12, 13, microsecond=5000)] * 3),
    "ids": (
        "interval day(9) to fraction(5)",
        [
            dt.timedelta(days=123456789, seconds=1, microseconds=10),
            dt.timedelta(microseconds=-10),
            dt.timedelta(),
        ],
    ),
    "ihm": ("interval hour(5) to minute", [dt.timedelta(hours=99999), dt.timedelta(minutes=-1), None]),
    "iff": ("interval fraction to fraction(5)", [dt.timedelta(microseconds=5000)] * 3),
    "iym": ("interval year(9) to month", [ifx.IntervalYM(-14), ifx.IntervalYM.of(123456789, 6), None]),
    "imm": ("interval month(4) to month", [ifx.IntervalYM(1234), ifx.IntervalYM(-5), None]),
}


def _all_types(connection, name: str) -> None:
    columns = ", ".join(f"{column} {kind}" for column, (kind, _) in UNL_COLUMNS.items())
    connection.cursor().execute(f"create temp table {name} (n serial, {columns}) with no log")


def test_unload_and_load_every_type(conn, cur, tmp_path):
    _all_types(conn, "t_from")
    _all_types(conn, "t_to")
    marks = ", ".join("?" * len(UNL_COLUMNS))
    rows = [*zip(*(values for _, values in UNL_COLUMNS.values()), strict=True), (None,) * len(UNL_COLUMNS)]
    cur.executemany(f"insert into t_from ({', '.join(UNL_COLUMNS)}) values ({marks})", rows)

    first, second = tmp_path / "first.unl", tmp_path / "second.unl"
    assert conn.unload("select * from t_from order by n", first) == 4
    assert conn.load("t_to", first) == 4
    cur.execute("select * from t_to order by n")
    assert [row[1:] for row in cur] == rows
    assert conn.unload("select * from t_to order by n", str(second)) == 4
    assert first.read_bytes() == second.read_bytes()


def test_unloaded_text_is_what_the_server_writes(conn, cur):
    """The server's own conversion to text, without the padding of its intervals."""
    _all_types(conn, "t_text")
    names = [name for name, (kind, _) in UNL_COLUMNS.items() if kind.startswith(("datetime", "interval"))]
    marks = ", ".join("?" * len(names))
    for values in zip(*(UNL_COLUMNS[name][1] for name in names), strict=True):
        cur.execute(f"insert into t_text ({', '.join(names)}) values ({marks})", values)
    output = io.StringIO()
    conn.unload(f"select {', '.join(names)} from t_text order by n", output)
    cur.execute(f"select {', '.join(f'{name}::lvarchar' for name in names)} from t_text order by n")
    expected = ["".join(f"{(value or '').strip()}|" for value in row) for row in cur]
    assert output.getvalue().splitlines() == expected


def test_load_in_portions(server, table, tmp_path):
    path = tmp_path / "rows.unl"
    path.write_text("".join(f"{i}|\n" for i in range(2500)), encoding="utf-8")
    seen = []
    with ifx.connect(**server, database="ifxthin_log") as connection:

        def commit(rows):
            connection.commit()
            seen.append((rows, _count(server)))

        assert connection.load(table, path, batch_size=1200, on_batch=commit) == 2500
        assert seen == [(1200, 1200), (2400, 2400)]
        assert connection.in_transaction
        connection.rollback()  # the incomplete last batch was not committed
        assert _count(server) == 2400

        copied = []
        output = io.StringIO()

        def progress(rows):
            connection.commit()
            copied.append(rows)

        connection.fetch_buffer_size = 4096
        query = "select a from t_tx order by a"
        assert connection.unload(query, output, hold=True, batch_size=1000, on_batch=progress) == 2400
        assert copied == [1000, 2000]
        assert output.getvalue() == "".join(f"{i}|\n" for i in range(2400))


def test_load_without_transactions(server, databases, table):
    with ifx.connect(**server, database="ifxthin_log", autocommit=True) as connection:
        with pytest.raises(ifx.LoadError) as info:
            connection.load(table, io.StringIO("1|\n2|\nx|\n4|\n"))
        assert (info.value.row, info.value.column, info.value.text) == (3, "a", "x")
        assert _count(server) == 2
    with ifx.connect(**server, database="ifxthin_nolog") as connection:
        connection.cursor().execute("create temp table t_n (a int)")
        assert connection.load("t_n", io.StringIO("1|\n2|\n")) == 2


def test_load_errors_name_the_record(conn, cur):
    cur.execute("create temp table t_le (a int, v lvarchar(5), d decimal(4,2)) with no log")
    cur.execute("create unique index i_le on t_le (a)")

    def fails(text, **options):
        with pytest.raises(ifx.LoadError) as info:
            conn.load("t_le", io.StringIO(text), **options)
        assert not info.value.connection_unusable
        return info.value

    error = fails("".join(f"{i}||\n" for i in range(1500)).replace("1400|", "3|"), columns=["a", "v"])
    assert (error.row, error.sqlcode, error.isamcode, error.column) == (1401, -239, -100, None)
    assert isinstance(error.__cause__, ifx.IntegrityError)
    cur.execute("select count(*) from t_le")
    assert cur.fetchone()[0] == 1400

    error = fails("2001|toolong||\n")  # the server would cut it silently
    assert (error.row, error.column, error.text, error.sqlcode) == (1, "v", "toolong", -1279)
    assert "toolong" not in str(error)
    assert fails("2001|||\n2002||123.45|\n").row == 2
    assert fails("2003|||\n2004||\n").row == 2  # a field is missing
    error = fails("1|\n", columns=["nothing"])
    assert (error.row, error.sqlcode) == (0, -217)
    with pytest.raises(ifx.LoadError) as info:
        conn.load("missing_table", io.StringIO("1|\n"))
    assert (info.value.row, info.value.sqlcode) == (0, -206)
    with pytest.raises(ifx.ProgrammingError):
        conn.load("t_le", io.StringIO("1|\n"), columns="a")


def test_unload_refuses_before_it_touches_the_file(conn, cur, tmp_path):
    cur.execute("create temp table t_ur (a int, t text) with no log")
    path = tmp_path / "keep.unl"
    path.write_text("precious", encoding="utf-8")
    with pytest.raises(ifx.NotSupportedError, match=r"'t' \(text\)"):
        conn.unload("select * from t_ur", path)
    with pytest.raises(ifx.NotSupportedError):
        conn.load("t_ur", path)
    with pytest.raises(ifx.ProgrammingError):
        conn.unload("select * from missing_table", path)
    with pytest.raises(ifx.ProgrammingError, match="no result set"):
        conn.unload("delete from t_ur", path)
    assert path.read_text(encoding="utf-8") == "precious"


def test_unload_and_load_options(server, databases, tmp_path):
    path = tmp_path / "polish.unl"
    env = {"DBDATE": "DMY4."}
    with ifx.connect(**server, database="ifxthin_utf8", env=env, row_factory=ifx.dict_row) as connection:
        cursor = connection.cursor()
        cursor.execute("create temp table t_o (v varchar(40), d date, n decimal(8,2)) with no log")
        path.write_bytes("﻿Żółć;31.12.2008;1,50;\n".encode())  # with a byte order mark
        numbers = ifx.TextFormat(dbdate="DMY4.", decimal_separator=",")
        assert connection.load("t_o", path, delimiter=";", text_format=numbers) == 1
        sql = "select v, d, n from t_o where v = :v"
        assert connection.unload(sql, path, {"v": "Żółć"}, encoding="cp1250") == 1
        assert path.read_bytes() == "Żółć|31.12.2008|1.50|\n".encode("cp1250")
        with pytest.raises(ifx.LoadError, match="encoding") as info:
            connection.load("t_o", path)
        assert info.value.row == 0
        assert connection.load("t_o", path, ["v", "d", "n"], encoding="cp1250") == 1
        with pytest.raises(ifx.DataError, match="row 1"):
            connection.unload(sql, path, {"v": "Żółć"}, encoding="ascii")
