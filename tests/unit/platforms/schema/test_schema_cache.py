# SPDX-License-Identifier: MIT
"""Tests for SchemaCache."""
import pytest
from pathlib import Path
from the_data_clinic.platforms.schema.cache import SchemaCache
from the_data_clinic.platforms.schema.index import ColumnInfo, SchemaIndex


@pytest.fixture
def cache(tmp_path) -> SchemaCache:
    return SchemaCache(tmp_path / "schema_cache.yaml")


def test_load_absent_returns_empty(cache):
    index = cache.load()
    assert len(index) == 0


def test_update_and_load(cache):
    cache.update("patient", [
        ColumnInfo("patient_id", "BIGINT"),
        ColumnInfo("date_of_birth", "DATE"),
    ])
    cache.save()
    loaded = cache.load()
    assert loaded.has_table("patient")
    assert loaded.has_column("patient", "patient_id")


def test_is_stale_when_absent(cache):
    assert cache.is_stale()


def test_not_stale_after_save(cache):
    cache.update("t", [ColumnInfo("c", "STRING")])
    cache.save()
    cache.load()  # populate _data
    assert not cache.is_stale(max_age_hours=1)


def test_table_hash_consistent(cache):
    cols = [ColumnInfo("id", "BIGINT"), ColumnInfo("name", "STRING")]
    cache.update("mytable", cols)
    h1 = cache.table_hash("mytable")
    cache.update("mytable", cols)
    h2 = cache.table_hash("mytable")
    assert h1 == h2


def test_table_hash_changes_on_schema_change(cache):
    cache.update("t", [ColumnInfo("col_a", "STRING")])
    h1 = cache.table_hash("t")
    cache.update("t", [ColumnInfo("col_a", "STRING"), ColumnInfo("col_b", "INT")])
    h2 = cache.table_hash("t")
    assert h1 != h2
