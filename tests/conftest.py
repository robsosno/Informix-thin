"""Fixtures for the live tests.

They create their own databases, all named ``ifxthin_*``, and drop them afterwards.
Nothing else on the server is changed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import informix_thin
from livesettings import connect_arguments

DATABASES = {
    "ifxthin_log": "create database ifxthin_log with log",
    "ifxthin_nolog": "create database ifxthin_nolog",
    "ifxthin_ansi": "create database ifxthin_ansi with log mode ansi",
}


@pytest.fixture(scope="session")
def server() -> dict:
    arguments = connect_arguments()
    if arguments is None:
        pytest.skip("no test server configured (see tests/livesettings.py)")
    return arguments


def _drop(cursor, name: str) -> None:
    try:
        cursor.execute(f"drop database {name}")
    except informix_thin.Error as exc:
        if exc.sqlcode != -329:  # it does not exist
            raise


@pytest.fixture(scope="session")
def databases(server):
    with informix_thin.connect(**server, autocommit=True) as admin:
        cursor = admin.cursor()
        for name, sql in DATABASES.items():
            _drop(cursor, name)
            cursor.execute(sql)
            cursor.execute("close database")
    # A UTF-8 database: its locale is set by the session that creates it.
    env = {"DB_LOCALE": "en_us.utf8"}
    with informix_thin.connect(**server, autocommit=True, env=env) as admin:
        cursor = admin.cursor()
        _drop(cursor, "ifxthin_utf8")
        cursor.execute("create database ifxthin_utf8 with log")
    yield (*DATABASES, "ifxthin_utf8")
    with informix_thin.connect(**server, autocommit=True) as admin:
        cursor = admin.cursor()
        for name in DATABASES:
            _drop(cursor, name)
    # A database can only be dropped by a session with its locale.
    with informix_thin.connect(**server, autocommit=True, env=env) as admin:
        _drop(admin.cursor(), "ifxthin_utf8")


@pytest.fixture
def conn(server, databases):
    """A connection to the logged test database, autocommit off (the default)."""
    with informix_thin.connect(**server, database="ifxthin_log") as connection:
        yield connection


@pytest.fixture
def cur(conn):
    with conn.cursor() as cursor:
        yield cursor
