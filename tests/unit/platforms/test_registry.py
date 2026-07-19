# SPDX-License-Identifier: MIT
"""Tests for platform registry."""
import pytest
from the_data_clinic.platforms.registry import get_connector, registered_platforms


def test_registered_platforms_contains_all_four():
    platforms = registered_platforms()
    assert "sqlserver" in platforms
    assert "databricks" in platforms
    assert "snowflake" in platforms
    assert "postgres" in platforms


def test_get_connector_unknown_raises():
    with pytest.raises(KeyError, match="unknown_db"):
        get_connector("unknown_db", {})


def test_get_connector_returns_correct_type():
    from the_data_clinic.platforms.sqlserver import SqlServerConnector
    conn = get_connector("sqlserver", {"server": "x", "database": "y"})
    assert isinstance(conn, SqlServerConnector)
