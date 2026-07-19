# SPDX-License-Identifier: MIT
"""Tests for the T-SQL structural linter."""
from the_data_clinic.platforms.sqlserver.linter import lint_tsql
from the_data_clinic.platforms.base import Severity


def test_select_star_flagged():
    results = lint_tsql("SELECT * FROM patients")
    rules = {r.rule for r in results}
    assert "no-select-star" in rules


def test_nolock_flagged():
    results = lint_tsql("SELECT id FROM t WITH (NOLOCK)")
    assert any(r.rule == "no-nolock" for r in results)


def test_dynamic_exec_flagged():
    results = lint_tsql("EXEC('SELECT ' + @tbl)")
    assert any(r.rule == "no-dynamic-sql-exec" for r in results)


def test_clean_sql_no_results():
    sql = "SELECT patient_id, dob FROM patients WHERE nhs_number = ?"
    results = lint_tsql(sql)
    assert all(r.severity != Severity.ERROR for r in results)


def test_lint_result_has_line_number():
    results = lint_tsql("SELECT *\nFROM foo")
    star = next(r for r in results if r.rule == "no-select-star")
    assert star.line == 1
