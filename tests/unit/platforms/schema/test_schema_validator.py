# SPDX-License-Identifier: MIT
"""Tests for SchemaValidator."""
from the_data_clinic.platforms.schema.index import SchemaIndex
from the_data_clinic.platforms.schema.validator import validate_sql
from the_data_clinic.platforms.base import Severity


PATIENT_ENCOUNTER_INDEX = SchemaIndex.from_dict({
    "patient": [
        {"name": "patient_id", "data_type": "BIGINT"},
        {"name": "date_of_birth", "data_type": "DATE"},
    ],
    "encounter": [
        {"name": "encounter_id", "data_type": "BIGINT"},
        {"name": "patient_id", "data_type": "BIGINT"},
        {"name": "encounter_date", "data_type": "DATE"},
    ],
})


def test_clean_sql_no_errors():
    sql = """
    SELECT p.patient_id, e.encounter_date
    FROM patient p
    JOIN encounter e ON p.patient_id = e.patient_id
    """
    results = validate_sql(sql, PATIENT_ENCOUNTER_INDEX)
    errors = [r for r in results if r.severity == Severity.ERROR]
    assert not errors, f"Unexpected errors: {errors}"


def test_unknown_table_flagged():
    sql = "SELECT * FROM nonexistent_table"
    results = validate_sql(sql, PATIENT_ENCOUNTER_INDEX)
    assert any(r.rule == "schema-unknown-table" for r in results)


def test_unknown_column_flagged():
    sql = "SELECT encounter.agenbr FROM encounter"
    results = validate_sql(sql, PATIENT_ENCOUNTER_INDEX)
    assert any(r.rule == "schema-unknown-column" for r in results)


def test_known_column_not_flagged():
    sql = "SELECT encounter.patient_id FROM encounter"
    results = validate_sql(sql, PATIENT_ENCOUNTER_INDEX)
    assert not any(r.rule == "schema-unknown-column" for r in results)


def test_alias_surfaced_as_info():
    sql = "SELECT e.encounter_date FROM encounter e"
    results = validate_sql(sql, PATIENT_ENCOUNTER_INDEX)
    # 'e' is an alias — may appear as INFO, not ERROR
    errors = [r for r in results if r.severity == Severity.ERROR]
    assert not errors


def test_empty_index_returns_no_results():
    sql = "SELECT * FROM any_table JOIN another ON 1=1"
    results = validate_sql(sql, SchemaIndex.empty())
    assert results == []


def test_multiple_unknown_columns():
    sql = """
    SELECT encounter.agenbr, encounter.communitypartnernm
    FROM encounter
    """
    results = validate_sql(sql, PATIENT_ENCOUNTER_INDEX)
    col_errors = [r for r in results if r.rule == "schema-unknown-column"]
    assert len(col_errors) == 2
