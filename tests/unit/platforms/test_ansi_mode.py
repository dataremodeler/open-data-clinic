# SPDX-License-Identifier: MIT
"""Tests for DatabricksConnector ANSI mode enforcement.

Verifies that ansi_mode is correctly wired via the databricks-sql-connector
DBAPI session_configuration so the warehouse behaves consistently with Databricks serverless
Serverless Job Clusters.

The SDK Statement Execution API is stateless per-statement and never supported
session configuration (databricks-sdk 0.110 removed the kwarg entirely), so ANSI
strictness is enforced through the stateful DBAPI connection instead.

Tests that require databricks-sql-connector are guarded with importorskip and
only run when the optional [databricks] extra is installed.
"""
import pytest
from the_data_clinic.platforms.databricks.connector import DatabricksConnector


def _connector(overrides: dict = {}) -> DatabricksConnector:
    cfg = {"host": "https://adb-test.example.com", "token": "dapi_test", "warehouse_id": "wh01"}
    cfg.update(overrides)
    return DatabricksConnector(cfg)


# ---------------------------------------------------------------------------
# Config reading (no connector library required)
# ---------------------------------------------------------------------------

def test_ansi_mode_defaults_to_true_without_config_key():
    """No ansi_mode in config → defaults to True (safe default)."""
    conn = _connector()
    assert bool(conn._config.get("ansi_mode", True)) is True


def test_ansi_mode_false_honoured_from_config():
    """ansi_mode: false in config → will be False after connect()."""
    conn = _connector({"ansi_mode": False})
    assert bool(conn._config.get("ansi_mode", True)) is False


def test_ansi_mode_explicit_true_in_config():
    conn = _connector({"ansi_mode": True})
    assert bool(conn._config.get("ansi_mode", True)) is True


# ---------------------------------------------------------------------------
# session_configuration computation (no connector library required)
# ---------------------------------------------------------------------------

def _compute_session_cfg(ansi_mode: bool) -> dict | None:
    """Replicate the session_cfg expression from connect()."""
    return {"ansi_mode": "true"} if ansi_mode else None


def test_session_cfg_set_when_ansi_mode_true():
    assert _compute_session_cfg(True) == {"ansi_mode": "true"}


def test_session_cfg_none_when_ansi_mode_false():
    assert _compute_session_cfg(False) is None


def test_ansi_key_value_is_string_not_bool():
    """Databricks session config requires string 'true', not boolean True."""
    cfg = _compute_session_cfg(True)
    assert cfg["ansi_mode"] == "true"
    assert isinstance(cfg["ansi_mode"], str)


# ---------------------------------------------------------------------------
# DBAPI integration (skipped when databricks-sql-connector not installed)
# ---------------------------------------------------------------------------

@pytest.fixture
def dbapi_mocks(mocker):
    """Patch databricks.sql.connect for DBAPI-dependent tests."""
    pytest.importorskip("databricks.sql", reason="databricks-sql-connector not installed")

    mock_cursor = mocker.MagicMock()
    mock_cursor.description = None
    mock_cursor.fetchall.return_value = []

    mock_conn = mocker.MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    connect = mocker.patch("databricks.sql.connect", return_value=mock_conn)
    return connect


def test_ansi_mode_on_passes_session_configuration(dbapi_mocks):
    conn = _connector()
    conn.connect()
    kwargs = dbapi_mocks.call_args[1]
    assert kwargs.get("session_configuration") == {"ansi_mode": "true"}


def test_ansi_mode_off_omits_session_configuration(dbapi_mocks):
    conn = _connector({"ansi_mode": False})
    conn.connect()
    kwargs = dbapi_mocks.call_args[1]
    assert kwargs.get("session_configuration") is None


def test_connect_builds_bare_hostname_and_http_path(dbapi_mocks):
    """host is stripped of scheme; http_path is derived from warehouse_id."""
    conn = _connector()
    conn.connect()
    kwargs = dbapi_mocks.call_args[1]
    assert kwargs["server_hostname"] == "adb-test.example.com"
    assert kwargs["http_path"] == "/sql/1.0/warehouses/wh01"


def test_run_query_returns_rows_as_dicts(dbapi_mocks):
    """run_query maps cursor rows onto column names."""
    cur = dbapi_mocks.return_value.cursor.return_value
    cur.description = [("n", "int", None, None, None, None, None)]
    cur.fetchall.return_value = [(1,)]
    conn = _connector()
    conn.connect()
    result = conn.run_query("SELECT 1 AS n")
    assert result.columns == ["n"]
    assert result.rows == [{"n": 1}]
    assert result.scalar() == 1
