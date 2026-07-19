# SPDX-License-Identifier: MIT
"""Tests for jinja_lint — the connection-free structural SQL linter.

Covers the two bug classes it exists to catch, which EXPLAIN and execution
cannot: implicit-alias (missing comma) and UNION branch column-count mismatch.
"""
from the_data_clinic.platforms.base import Severity
from the_data_clinic.platforms.databricks.jinja_lint import (
    lint_directory,
    lint_file,
    lint_sql,
)


def test_clean_select_has_no_findings():
    assert lint_sql("SELECT patient_id, admission_dt FROM encounters") == []


def test_implicit_alias_missing_comma_is_an_error():
    # Two identifiers separated by whitespace with no comma: Spark reads this as
    # `sending_id AS patient_nm`, silently dropping a column.
    results = lint_sql("SELECT sending_id   patient_nm FROM adt")
    assert any(r.rule == "implicit-alias" and r.severity == Severity.ERROR for r in results)


def test_explicit_as_alias_is_not_flagged():
    assert not any(
        r.rule == "implicit-alias"
        for r in lint_sql("SELECT sending_id AS patient_nm FROM adt")
    )


def test_comma_separated_columns_are_not_flagged():
    assert not any(
        r.rule == "implicit-alias"
        for r in lint_sql("SELECT sending_id, patient_nm FROM adt")
    )


def test_union_with_matching_column_counts_is_clean():
    sql = "SELECT a, b FROM t UNION ALL SELECT c, d FROM u"
    assert not any(r.rule == "union-column-mismatch" for r in lint_sql(sql))


def test_union_branch_column_mismatch_is_an_error():
    sql = "SELECT a, b FROM t UNION ALL SELECT c, d, e FROM u"
    results = lint_sql(sql)
    assert any(
        r.rule == "union-column-mismatch" and r.severity == Severity.ERROR
        for r in results
    )


def test_keywords_between_identifiers_do_not_false_positive():
    # `FROM` is a keyword — the implicit-alias rule must not fire on it.
    assert not any(
        r.rule == "implicit-alias"
        for r in lint_sql("SELECT patient_id FROM   encounters")
    )


def test_lint_file_reads_from_disk(tmp_path):
    p = tmp_path / "adt_master.jinja"
    p.write_text("SELECT sending_id   patient_nm FROM adt", encoding="utf-8")
    assert any(r.rule == "implicit-alias" for r in lint_file(p))


def test_lint_directory_skips_inactive_files(tmp_path):
    (tmp_path / "good.jinja").write_text("SELECT a, b FROM t", encoding="utf-8")
    (tmp_path / "broken.INACTIVE.jinja").write_text(
        "SELECT a   b FROM t", encoding="utf-8"
    )
    results = lint_directory(tmp_path)
    # The .INACTIVE file is skipped, so no implicit-alias finding surfaces.
    assert not any(r.rule == "implicit-alias" for r in results)
