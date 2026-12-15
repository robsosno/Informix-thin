# informix-thin

A Python driver (DB-API 2.0) for IBM Informix that speaks the native **SQLI** wire protocol
directly over a socket: no CSDK, no ODBC, no JVM, and no dependencies outside the standard
library. Python 3.11 or newer.

**Status: experimental, not production ready.** The driver was written with AI assistance and
needs much more testing. Try it on your own data before you rely on it.

## Install

```
pip install informix-thin
```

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

**You must call `commit()`.** Autocommit is off, as PEP 249 requires, and leaving the `with`
block rolls back what was not committed. Pass `autocommit=True` to commit every statement by
itself.

## Features

- positional (`?`) and named (`:name`) parameters
- TLS and PAM connections, server lookup in `sqlhosts`
- `DECIMAL`, `DATETIME`, `INTERVAL`, `BOOLEAN`, large objects, `JSON` and `BSON` as Python values
- time limits for statements (`timeout=`) and `conn.cancel()` from another thread
- a connection pool: `informix_thin.ConnectionPool`
- rows as tuples, dictionaries (`dict_row`) or named tuples (`namedtuple_row`)
- `conn.unload` and `conn.load` for the delimited text files of `dbaccess`:

```python
conn.unload("select * from orders", "orders.unl")
conn.load("orders_copy", "orders.unl")
conn.commit()
```

## Not supported yet

- `asyncio`
- ROW and collection values (select them as `column::lvarchar`)
- procedures with `OUT`/`INOUT` parameters
- scroll cursors and insert cursors
- the SQL functions `LOTOFILE` and `FILETOBLOB`

## See also

The [full documentation](https://github.com/robsosno/Informix-thin#readme) covers connection
arguments, type mapping, errors, the pool, and `load` and `unload` in detail.

[Informix.Data](https://github.com/robsosno/Informix.Data) is the managed .NET driver that this
package was ported from.

License: MIT. IBM and Informix are trademarks of their owners; this is an independent project.
