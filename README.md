# about
I'm a .NET developer without much python experience.
I've already created .NET driver without dependency on CSDK or DB2 driver.
From time to time I have to work with some scripts connecting to Informix database.
Unfortunately setting up standard driver is not an easy task.
I've asked my AI if it can create native python driver without dependencies from
my .NET one. It appeared that yes, it is quite possible.
Everything was created with Sonnet within one 5-hour limit.
Of course earlier work on .NET have taken much longer.

# informix-thin

A Python driver (DB-API 2.0) for IBM Informix that speaks the native **SQLI** wire protocol
directly over a socket: no CSDK, no ODBC, no JVM, and no dependencies outside the standard
library. Python 3.11 or newer.

Status: not production ready.
The reason is that much more testing is required than it is possible for me for after hours.

It is a port of [Informix.Data](https://github.com/robsosno/Informix.Data), the managed .NET
driver.

## Install

```
pip install informix-thin
```

This installs the plain Python version. To get the faster, compiled one, install from a clone of
this repository on a computer with a C compiler:

```
pip install .
```

The hot path is then compiled from the same `.py` files. Without a compiler the package is
installed as plain Python and behaves the same, only slower.
`informix_thin.__impl__` says which one is running.

## Use

```python
import informix_thin

with informix_thin.connect(
    "dbhost",
    9088,
    server="ol_informix",
    database="stores",
    user="me",
    password="secret",
) as conn:
    with conn.cursor() as cursor:
        cursor.execute("select customer_num, fname from customer where lname = ?", ("Miller",))
        for number, first_name in cursor:
            print(number, first_name)

        cursor.execute(
            "update customer set fname = :name where customer_num = :id", {"name": "Anna", "id": 101}
        )
    conn.commit()
```

### Transactions: you must call `commit()`

`autocommit` is **off**, as PEP 249 requires. Nothing is saved until `commit()`, and leaving a
`with informix_thin.connect(...)` block **rolls back** what was not committed, also when no
error occurred. Pass `autocommit=True` to commit every statement by itself.

With autocommit off, a transaction starts with the first statement, a `SELECT` included.
An open transaction keeps locks and, when it lasts, can fill the logical logs: commit or roll
back when you are done. A database without logging has no transactions, and in a `MODE ANSI`
database they start by themselves; both work with the same code.

`COMMIT` and `ROLLBACK` close open result sets. Use `cursor.execute(sql, hold=True)` to keep
reading across them.

### Connecting

| Argument | Meaning |
|---|---|
| `host`, `port` | leave `host` out to look `server` up in `sqlhosts` (`INFORMIXSQLHOSTS`, `INFORMIXDIR`, or the Windows registry) |
| `server` | the INFORMIXSERVER name |
| `database` | optional |
| `authentication` | `"pam"` for a PAM listener (`s=4`); `pam_handler(prompt, style)` answers other prompts |
| `ssl`, `ssl_ca_file`, `trust_server_certificate` | for an `onsocssl` listener |
| `db_locale` | for example `en_US.utf8`; when left out it is read from `sysmaster` |
| `env` | session variables such as `DBDATE` or `DELIMIDENT` |
| `login_timeout`, `timeout` | seconds for the login, and for one statement or fetch |
| `trim_char` | strip the trailing blanks of `CHAR` values |
| `row_factory` | `informix_thin.dict_row` or `informix_thin.namedtuple_row` |

### Types

| Informix | Python |
|---|---|
| SMALLINT, INTEGER, INT8, BIGINT, SERIAL* | `int` |
| DECIMAL, MONEY | `decimal.Decimal` |
| FLOAT, SMALLFLOAT | `float` |
| CHAR, NCHAR, VARCHAR, NVARCHAR, LVARCHAR, TEXT, CLOB | `str` |
| BYTE, BLOB | `bytes` |
| BOOLEAN | `bool` |
| DATE, DATETIME YEAR TO DAY | `datetime.date` |
| DATETIME HOUR/MINUTE/SECOND TO ... | `datetime.time` |
| DATETIME YEAR TO ... | `datetime.datetime` |
| other DATETIME (for example MONTH TO DAY) | `informix_thin.IfxDateTime` |
| INTERVAL DAY ... FRACTION | `datetime.timedelta` |
| INTERVAL YEAR TO MONTH | `informix_thin.IntervalYM` |
| JSON, BSON | `str` holding JSON |

Parameters take their Informix type from the Python type. Wrap a value when the column needs
something else: `Text`, `Clob`, `Blob`, `LVarchar`, `Json`, `Bson`. Plain `bytes` are sent as
`BYTE`. A `time` is sent as `HOUR TO SECOND` (or to `FRACTION`); in a `WHERE` clause on a
column with another range, for example `MINUTE TO SECOND`, the server fills the missing
fields with the current time, so use `IfxDateTime` there.

A `?` in the select list needs a cast (`select ?::int from ...`): Informix cannot type it.

### Errors and time limits

The exceptions are the PEP 249 ones, with `sqlcode`, `isamcode` and `offset`. After an SQL
error the connection stays usable.

`timeout=` bounds every statement and fetch: the driver interrupts the server and raises
`QueryTimeoutError`. `conn.cancel()` does the same from another thread. A connection that was
interrupted by its time limit is not reused by the pool.

### Pool

```python
pool = informix_thin.ConnectionPool(
    max_size=5, host="dbhost", server="ol_informix", user="me", password="secret", database="stores"
)
with pool.connection() as conn:
    conn.cursor().execute("update ...")
    conn.commit()
```

What was not committed is rolled back when the connection comes back. Session settings made
with SQL (`SET ISOLATION`, `SET LOCK MODE`) stay with the connection: give the pool a `reset`
function to undo them, or a `configure` function to set them on every new connection.

A connection may be shared by threads; they take turns (`threadsafety = 1`).

### Text files: `unload` and `load`

`unload` writes the result of any query to a delimited text file and `load` inserts such a file
into a table. The files are those of `UNLOAD` and `LOAD` in `dbaccess`; the types of the columns
decide how each field is converted.

```python
conn.unload("select * from orders where order_date > ?", "orders.unl", (date(2026, 1, 1),))
conn.load("orders_copy", "orders.unl")
conn.commit()
```

Both return the number of rows. `load` takes a list of columns when the file does not hold all of
them: `conn.load("orders_copy", "orders.unl", ["order_num", "order_date"])`. The table and the
column names become part of the SQL text: never take them from untrusted input.

| In the file | Meaning |
|---|---|
| `\|\|` | NULL |
| `\|\ \|` (backslash, blank) | an empty string |
| `\` before the delimiter, a backslash or a newline | that character, as data |

Character, numeric, `DATE`, `DATETIME`, `INTERVAL` and `BOOLEAN` columns are supported. Any other
type (`TEXT`, `BYTE`, `CLOB`, `BLOB`, `JSON`, `BSON`, `ROW`, collections) raises
`NotSupportedError` before the first row. `CHAR` values lose their padding. A text that is too
long for its column is an error; it is not cut.

| Argument | Meaning |
|---|---|
| `delimiter` | `"\|"` by default |
| `encoding` | of the file, UTF-8 by default (for example `"cp1250"`) |
| `text_format` | a `TextFormat`; by default dates follow the `DBDATE` given in `connect(env=...)`, else `12/31/2026` |
| `batch_size`, `on_batch` | call a function after every so many rows |

```python
polish = informix_thin.TextFormat(dbdate="DMY4.", decimal_separator=",")
conn.unload("select * from orders", "orders.unl", text_format=polish)  # 31.12.2026|1,50|
```

`load` never commits. One long transaction can fill the logical logs, so load a large file in
portions:

```python
conn.load("sales", "sales.unl", batch_size=50_000, on_batch=lambda rows: conn.commit())
conn.commit()  # the incomplete last batch
```

To commit during an `unload`, pass `hold=True`, or the commit closes the query being read.

A failed load raises `LoadError`. Its `row` is the number of the record that failed, counted from
1; the server accepted every record before it. It is 0 when the error is not about one record, for
example when the table is missing. `column` and `text` name the field that could not be converted.
`sqlcode` and `isamcode` are those of the original error, which is the `__cause__`.

### Wire trace

`connect(trace="wire.trace")` or the environment variable `INFORMIX_THIN_TRACE` writes a hex
dump of the traffic. The password is masked, but the dump holds your data.

## Not supported yet

- `asyncio`
- ROW and collection values (select them as `column::lvarchar`)
- procedures with `OUT`/`INOUT` parameters
- scroll cursors and insert cursors
- SQL that reads or writes files on the client: `LOTOFILE`, `FILETOBLOB`, and `LOAD FROM` and
  `UNLOAD TO` as statements (use `conn.load` and `conn.unload`)

## Development

```
uv sync
uv run pytest -m "not live"      # no server needed
uv run ruff check .
uv run mypy
```

Live tests need a server: see [tests/livesettings.py](tests/livesettings.py). They create
databases named `ifxthin_*` and drop them afterwards. `INFORMIX_THIN_IMPL=python` or
`cython` forces the plain or the compiled version.
