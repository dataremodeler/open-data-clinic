# SPDX-License-Identifier: MIT
"""Tests for JinjaProfiler — uses a mock connector."""
import pytest
from unittest.mock import MagicMock
from the_data_clinic.platforms.databricks.jinja_profile import JinjaProfiler
from the_data_clinic.platforms.base import QueryResult


def make_connector(scalar_value: int) -> MagicMock:
    conn = MagicMock()
    conn.run_query.return_value = QueryResult(
        rows=[{"_row_count": scalar_value}],
        columns=["_row_count"],
    )
    return conn


def test_profile_passes_with_sufficient_rows():
    conn = make_connector(100)
    profiler = JinjaProfiler(conn)
    result = profiler.profile("SELECT patient_id FROM patient", assert_min_rows=1)
    assert result.passed
    assert result.row_count == 100


def test_profile_fails_with_zero_rows():
    conn = make_connector(0)
    profiler = JinjaProfiler(conn)
    result = profiler.profile("SELECT patient_id FROM patient", assert_min_rows=1, tier="event")
    assert not result.passed
    assert "always wrong" in result.message.lower()


def test_profile_uses_tier_default_event():
    conn = make_connector(0)
    profiler = JinjaProfiler(conn)
    result = profiler.profile("SELECT 1", tier="event")
    # event tier default min_rows = 1, so 0 rows fails
    assert not result.passed


def test_profile_uses_tier_default_dimension():
    conn = make_connector(0)
    profiler = JinjaProfiler(conn)
    result = profiler.profile("SELECT 1", tier="dimension")
    # dimension tier default min_rows = 0, so 0 rows passes
    assert result.passed


def test_profile_handles_connector_error():
    conn = MagicMock()
    conn.run_query.side_effect = RuntimeError("connection lost")
    profiler = JinjaProfiler(conn)
    result = profiler.profile("SELECT 1")
    assert not result.passed
    assert result.is_error
    assert "connection lost" in result.error


def test_profile_no_wrap_counts_result_rows():
    conn = MagicMock()
    conn.run_query.return_value = QueryResult(
        rows=[{"a": 1}, {"a": 2}, {"a": 3}],
        columns=["a"],
    )
    profiler = JinjaProfiler(conn)
    result = profiler.profile("SELECT a FROM t", wrap_in_count=False, assert_min_rows=2)
    assert result.row_count == 3
    assert result.passed
