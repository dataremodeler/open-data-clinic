# SPDX-License-Identifier: MIT
"""Postgres connector tests — fake psycopg2 injected via sys.modules.

Covers the read-only enforcement added in Step 3 (connector honesty):
the session must be opened with `default_transaction_read_only=on` so the
server rejects writes regardless of client-side SQL guarding.
"""
from __future__ import annotations

import sys
import types
import typing

import pytest

from the_data_clinic.platforms.postgres.connector import PostgresConnector

_CONFIG = {
    "host": "localhost",
    "database": "clinic",
    "username": "tdc",
    "password": "secret",  # synthetic test credential
}


class _FakeCursor:
    class _Col:
        def __init__(self, name):
            self.name = name

    description: typing.ClassVar = [_Col("id"), _Col("ward")]

    def __init__(self) -> None:
        self.executed: list[tuple[str, list | None]] = []

    def execute(self, sql, params):
        self.executed.append((sql, params))

    def fetchall(self):
        return [{"id": 1, "ward": "A"}]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _FakeConnection:
    def __init__(self) -> None:
        self.autocommit = False
        self.closed = False
        self._cursor = _FakeCursor()

    def cursor(self, cursor_factory=None):
        self.cursor_factory_seen = cursor_factory
        return self._cursor

    def close(self):
        self.closed = True


@pytest.fixture
def fake_psycopg2(monkeypatch):
    """Install a fake `psycopg2` (+ .extras) module and return it."""
    mod = types.ModuleType("psycopg2")
    extras = types.ModuleType("psycopg2.extras")
    extras.RealDictCursor = object()
    mod.extras = extras
    mod.connect_kwargs = None

    def connect(**kwargs):
        mod.connect_kwargs = kwargs
        return _FakeConnection()

    mod.connect = connect
    monkeypatch.setitem(sys.modules, "psycopg2", mod)
    monkeypatch.setitem(sys.modules, "psycopg2.extras", extras)
    return mod


def test_session_is_read_only(fake_psycopg2):
    conn = PostgresConnector(_CONFIG)
    conn.connect()
    assert "default_transaction_read_only=on" in fake_psycopg2.connect_kwargs["options"]


def test_connect_defaults(fake_psycopg2):
    conn = PostgresConnector(_CONFIG)
    conn.connect()
    kwargs = fake_psycopg2.connect_kwargs
    assert kwargs["port"] == 5432
    assert kwargs["sslmode"] == "require"
    assert kwargs["connect_timeout"] == 30
    assert conn._conn.autocommit is True


def test_run_query_returns_rows(fake_psycopg2):
    conn = PostgresConnector(_CONFIG)
    result = conn.run_query("SELECT id, ward FROM beds")
    assert result.row_count == 1
    assert result.columns == ["id", "ward"]
    assert result.rows[0]["ward"] == "A"


def test_run_query_uses_real_dict_cursor(fake_psycopg2):
    conn = PostgresConnector(_CONFIG)
    conn.connect()
    conn.run_query("SELECT 1")
    assert conn._conn.cursor_factory_seen is fake_psycopg2.extras.RealDictCursor


def test_disconnect_closes(fake_psycopg2):
    conn = PostgresConnector(_CONFIG)
    conn.connect()
    held = conn._conn
    conn.disconnect()
    assert held.closed is True
    assert conn._conn is None


def test_missing_driver_raises_helpful_import_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg2", None)
    monkeypatch.setitem(sys.modules, "psycopg2.extras", None)
    conn = PostgresConnector(_CONFIG)
    with pytest.raises(ImportError, match="psycopg2-binary"):
        conn.connect()
