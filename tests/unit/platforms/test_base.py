# SPDX-License-Identifier: MIT
"""Tests for platform base types."""
from the_data_clinic.platforms.base import LintResult, QueryResult, Severity


def test_lint_result_blocking():
    assert LintResult(message="bad", severity=Severity.ERROR).is_blocking()
    assert not LintResult(message="warn", severity=Severity.WARNING).is_blocking()
    assert not LintResult(message="info", severity=Severity.INFO).is_blocking()


def test_query_result_row_count():
    qr = QueryResult(rows=[{"a": 1}, {"a": 2}], columns=["a"])
    assert qr.row_count == 2


def test_query_result_scalar():
    qr = QueryResult(rows=[{"n": 42}], columns=["n"])
    assert qr.scalar() == 42


def test_query_result_scalar_empty():
    qr = QueryResult(rows=[], columns=[])
    assert qr.scalar() is None
