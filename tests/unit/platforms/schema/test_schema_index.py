# SPDX-License-Identifier: MIT
"""Tests for SchemaIndex."""
import pytest
from the_data_clinic.platforms.schema.index import ColumnInfo, SchemaIndex


@pytest.fixture
def simple_index() -> SchemaIndex:
    return SchemaIndex.from_dict({
        "patient": [
            {"name": "patient_id", "data_type": "BIGINT"},
            {"name": "date_of_birth", "data_type": "DATE"},
            {"name": "sex", "data_type": "STRING"},
        ],
        "encounter": [
            {"name": "encounter_id", "data_type": "BIGINT"},
            {"name": "patient_id", "data_type": "BIGINT"},
            {"name": "encounter_date", "data_type": "DATE"},
        ],
    })


def test_has_table(simple_index):
    assert simple_index.has_table("patient")
    assert simple_index.has_table("PATIENT")  # case-insensitive
    assert not simple_index.has_table("nonexistent")


def test_has_column(simple_index):
    assert simple_index.has_column("patient", "patient_id")
    assert simple_index.has_column("PATIENT", "PATIENT_ID")  # case-insensitive
    assert not simple_index.has_column("patient", "nonexistent_col")
    assert not simple_index.has_column("nonexistent", "any_col")


def test_get_columns(simple_index):
    cols = simple_index.get_columns("patient")
    assert len(cols) == 3
    assert all(isinstance(c, ColumnInfo) for c in cols)


def test_tables(simple_index):
    assert set(simple_index.tables()) == {"patient", "encounter"}


def test_len(simple_index):
    assert len(simple_index) == 2


def test_empty():
    index = SchemaIndex.empty()
    assert len(index) == 0
    assert not index.has_table("anything")


def test_merge():
    a = SchemaIndex.from_dict({"t1": [{"name": "col1"}]})
    b = SchemaIndex.from_dict({"t2": [{"name": "col2"}]})
    merged = a.merge(b)
    assert merged.has_table("t1")
    assert merged.has_table("t2")


def test_to_dict_roundtrip(simple_index):
    d = simple_index.to_dict()
    rebuilt = SchemaIndex.from_dict(d["tables"])
    assert rebuilt.has_table("patient")
    assert rebuilt.has_column("encounter", "encounter_date")


def test_from_yaml(tmp_path, simple_index):
    import yaml
    cache_path = tmp_path / "schema.yaml"
    cache_path.write_text(yaml.dump(simple_index.to_dict()))
    loaded = SchemaIndex.from_yaml(cache_path)
    assert loaded.has_table("patient")
    assert loaded.has_column("encounter", "patient_id")
