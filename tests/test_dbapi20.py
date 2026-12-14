"""The public PEP 249 compliance suite, run against a real server.

``dbapi20.py`` is public domain and copied unchanged from psycopg
(tests/dbapi20.py at commit 62c5298).
"""

from __future__ import annotations

import pytest

import dbapi20
import informix_thin

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def lower_function(server, databases):
    """``callproc`` needs a routine; Informix does not run its built-in ``lower`` as one."""
    name = "dbapi20test_lower"
    with informix_thin.connect(**server, database="ifxthin_log", autocommit=True) as conn:
        conn.cursor().execute(
            f"create function {name}(s varchar(20)) returning varchar(20); return lower(s); end function"
        )
    yield name
    with informix_thin.connect(**server, database="ifxthin_log", autocommit=True) as conn:
        conn.cursor().execute(f"drop function {name}")


class TestDatabaseAPI20(dbapi20.DatabaseAPI20Test):
    driver = informix_thin

    @pytest.fixture(autouse=True)
    def _server(self, server, lower_function):
        self.connect_kw_args = {**server, "database": "ifxthin_log"}
        self.lower_func = lower_function

    def test_setoutputsize(self):
        # The suite leaves this one to the driver: here both calls change nothing.
        con = self._connect()
        try:
            cur = con.cursor()
            cur.setoutputsize(1)
            cur.setoutputsize(1, 0)
            cur.execute("select tabname from systables where tabid = 1")
            self.assertEqual(cur.fetchall(), [("systables",)])
        finally:
            con.close()
