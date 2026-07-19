# SPDX-License-Identifier: MIT
"""Snowflake connector tests — fake driver injected via sys.modules.

Regression coverage for the run_query NameError: `snowflake.connector` was
referenced in run_query but only imported inside connect(), so any query
raised NameError even with the driver installed.
"""
from __future__ import annotations

import sys
import types
import typing

import pytest

from the_data_clinic.platforms.snowflake.connector import SnowflakeConnector

_CONFIG = {
    "account": "xy12345.us-east-1",
    "user": "tdc",
    "password": "secret",  # synthetic test credential
    "warehouse": "wh",
    "database": "db",
    "schema": "sc",
}


class _FakeCursor:
    description: typing.ClassVar = [("ID",), ("NAME",)]

    def __init__(self) -> None:
        self.executed: list[tuple[str, dict]] = []

    def execute(self, sql, params):
        self.executed.append((sql, params))

    def fetchall(self):
        return [{"ID": 1, "NAME": "alpha"}, {"ID": 2, "NAME": "beta"}]


class _FakeConnection:
    def __init__(self) -> None:
        self.cursor_factory_seen = None
        self.closed = False
        self._cursor = _FakeCursor()

    def cursor(self, factory):
        self.cursor_factory_seen = factory
        return self._cursor

    def close(self):
        self.closed = True


@pytest.fixture
def fake_snowflake(monkeypatch):
    """Install a fake `snowflake.connector` module and return it."""
    connector_mod = types.ModuleType("snowflake.connector")
    connector_mod.DictCursor = object()
    connector_mod.connect_kwargs = None

    def connect(**kwargs):
        connector_mod.connect_kwargs = kwargs
        return _FakeConnection()

    connector_mod.connect = connect
    snowflake_mod = types.ModuleType("snowflake")
    snowflake_mod.connector = connector_mod
    monkeypatch.setitem(sys.modules, "snowflake", snowflake_mod)
    monkeypatch.setitem(sys.modules, "snowflake.connector", connector_mod)
    return connector_mod


def test_run_query_does_not_name_error(fake_snowflake):
    conn = SnowflakeConnector(_CONFIG)
    result = conn.run_query("SELECT * FROM t")
    assert result.row_count == 2
    assert result.columns == ["ID", "NAME"]
    assert result.rows[0]["NAME"] == "alpha"


def test_run_query_uses_dict_cursor(fake_snowflake):
    conn = SnowflakeConnector(_CONFIG)
    conn.connect()
    conn.run_query("SELECT 1")
    assert conn._conn.cursor_factory_seen is fake_snowflake.DictCursor


def test_connect_passes_config_and_is_idempotent(fake_snowflake):
    conn = SnowflakeConnector(_CONFIG)
    conn.connect()
    first = conn._conn
    conn.connect()
    assert conn._conn is first
    assert fake_snowflake.connect_kwargs["account"] == "xy12345.us-east-1"
    assert fake_snowflake.connect_kwargs["role"] is None


def test_disconnect_closes(fake_snowflake):
    conn = SnowflakeConnector(_CONFIG)
    conn.connect()
    held = conn._conn
    conn.disconnect()
    assert held.closed is True
    assert conn._conn is None


def test_missing_driver_raises_helpful_import_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "snowflake", None)
    monkeypatch.setitem(sys.modules, "snowflake.connector", None)
    conn = SnowflakeConnector(_CONFIG)
    with pytest.raises(ImportError, match="the-data-clinic\\[snowflake\\]"):
        conn.connect()
