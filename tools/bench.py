"""Measure the row decoder (no server) and, with a test server, real fetches.

uv run python tools/bench.py
INFORMIX_THIN_IMPL=python uv run python tools/bench.py
"""

from __future__ import annotations

import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import informix_thin  # noqa: E402
from informix_thin._codec import rows as codec_rows  # noqa: E402
from livesettings import connect_arguments  # noqa: E402

ROWS = 100_000


def decoder(plan: list, row: bytes) -> float:
    """Microseconds per row."""
    message = struct.pack(">hhi", 14, 0, len(row)) + row + bytes(len(row) & 1)
    buf = bytearray(message * ROWS)
    best = float("inf")
    for _ in range(5):
        found: list = []
        started = time.perf_counter()
        codec_rows.decode_tuples(buf, 0, plan, True, "iso8859-1", False, True, True, found, [])
        best = min(best, time.perf_counter() - started)
        assert len(found) == ROWS
    return best / ROWS * 1e6


def main() -> None:
    print("implementation:", informix_thin.__impl__)
    integer = (codec_rows.K_INT, 0, 4, 0, "i")
    varchar = (codec_rows.K_VARCHAR, 0, 21, 0, "v")
    row = struct.pack(">i", 424242) * 3 + b"\x0ahello world"[:11] * 2
    print(f"3 INT + 2 VARCHAR:          {decoder([integer] * 3 + [varchar] * 2, row):.3f} us/row")
    mixed = [
        integer,
        (codec_rows.K_DECIMAL, 0, 7, 2, "d"),
        (codec_rows.K_DATE, 0, 4, 0, "t"),
        (codec_rows.K_DATETIME, 0, 8, 0x0E0A, "s"),
        (codec_rows.K_CHAR, 0, 20, 0, "c"),
    ]
    row = (
        struct.pack(">i", 1)
        + bytes((0xC3, 1, 23, 45, 67, 0, 0))
        + struct.pack(">i", 46000)
        + bytes((0xC7, 20, 26, 12, 13, 14, 15, 16))
        + b"some text".ljust(20)
    )
    print(f"INT DECIMAL DATE DATETIME CHAR: {decoder(mixed, row):.3f} us/row")

    arguments = connect_arguments()
    if arguments is None:
        return
    with informix_thin.connect(**arguments, database="sysmaster") as conn:
        cur = conn.cursor()
        sql = (
            "select first 100000 a.tabid, a.colno, a.colname, a.coltype, b.tabname, b.created "
            "from syscolumns a, systables b where b.tabid <= 40"
        )
        best = float("inf")
        for _ in range(3):
            started = time.perf_counter()
            cur.execute(sql)
            count = len(cur.fetchall())
            best = min(best, time.perf_counter() - started)
        print(f"query of {count} rows from the server: {best:.3f} s ({best / count * 1e6:.2f} us/row)")


if __name__ == "__main__":
    main()
