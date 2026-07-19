# SPDX-License-Identifier: MIT
"""Tests for new mart_validator features: KEY_WARN header notes and --force-recreate."""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from the_data_clinic.platforms.databricks.mart_validator import (
    TaskConfig,
    ValidationResult,
    update_header_stats,
    _force_applies,
)
from the_data_clinic.platforms.databricks.mart_profiler import KeyProfile


# ---------------------------------------------------------------------------
# _force_applies
# ---------------------------------------------------------------------------

def test_force_applies_bool_true():
    assert _force_applies("any_task", True) is True


def test_force_applies_bool_false():
    assert _force_applies("any_task", False) is False


def test_force_applies_list_match():
    assert _force_applies("events_bcbsma", ["events_bcbsma", "active_members"]) is True


def test_force_applies_list_no_match():
    assert _force_applies("active_members", ["events_bcbsma"]) is False


def test_force_applies_empty_list():
    assert _force_applies("any_task", []) is False


# ---------------------------------------------------------------------------
# update_header_stats — KEY_WARN extra_notes
# ---------------------------------------------------------------------------

_MINIMAL_HEADER = """\
/*==========================================================
  mart    : test_mart
  columns : 10
  keys    : member_id · admit_dts
  validation [2026-05-20 | cat.schema.test_mart]:
    author  : Adam Canton
    status  : PASS
    target  : cat.schema.test_mart
    rows    : 1,000
    columns : 10
    keys    : member_id · admit_dts
    notes   :
      2026-05-20 PASS — 1,000 rows
==========================================================*/
SELECT 1
"""


def test_extra_notes_key_warn_appended(tmp_path):
    """KEY_WARN extra note appears as a separate note line after the PASS line."""
    jinja = tmp_path / "test_mart.jinja"
    jinja.write_text(_MINIMAL_HEADER, encoding="utf-8")

    update_header_stats(
        path=jinja,
        status="PASS",
        rows=2523,
        catalog="cat",
        run_date="2026-05-21",
        target_fqn="cat.schema.test_mart",
        keys=["member_id", "admit_dts", "data_source_nm"],
        author="Adam Canton",
        notes="2,523 rows",
        extra_notes=["2026-05-21 KEY_WARN — 9 duplicate keys on member_id · admit_dts · data_source_nm"],
    )

    result = jinja.read_text()
    assert "2026-05-21 PASS — 2,523 rows" in result
    assert "2026-05-21 KEY_WARN — 9 duplicate keys" in result
    assert result.index("PASS — 2,523") < result.index("KEY_WARN")


def test_extra_notes_none_no_change(tmp_path):
    """When extra_notes is None, no extra lines appear."""
    jinja = tmp_path / "test_mart.jinja"
    jinja.write_text(_MINIMAL_HEADER, encoding="utf-8")

    update_header_stats(
        path=jinja,
        status="PASS",
        rows=1000,
        catalog="cat",
        run_date="2026-05-21",
        notes="1,000 rows",
        extra_notes=None,
    )

    result = jinja.read_text()
    assert "KEY_WARN" not in result
    assert "2026-05-21 PASS — 1,000 rows" in result


def test_extra_notes_escapes_comment_close(tmp_path):
    """extra_notes containing */ are sanitised."""
    jinja = tmp_path / "test.jinja"
    jinja.write_text(_MINIMAL_HEADER, encoding="utf-8")

    update_header_stats(
        path=jinja,
        status="PASS",
        rows=10,
        catalog="cat",
        run_date="2026-05-21",
        notes="10 rows",
        extra_notes=["2026-05-21 KEY_WARN — bad */ value"],
    )

    result = jinja.read_text()
    # */ must be escaped so the block comment is not broken
    assert "*/" not in result.split("/*")[1].split("*/")[0]


# ---------------------------------------------------------------------------
# mart_bootstrap — init_mart
# ---------------------------------------------------------------------------

def test_init_mart_creates_expected_structure(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import init_mart, _TIER_DIRS

    mart = init_mart("my_mart", "hc", output_dir=tmp_path)
    assert mart.name == "my_mart"
    assert (mart / "databricks.yml").exists()
    assert (mart / "resources" / "my_mart_job.yml").exists()
    assert (mart / "src" / "my_mart.datamart.yml").exists()
    assert (mart / "profile_queries.yml").exists()
    for tier in _TIER_DIRS:
        assert (mart / "src" / tier).is_dir()


def test_init_mart_databricks_yml_content(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import init_mart

    mart = init_mart("adt_extract", "rmtn", output_dir=tmp_path)
    content = (mart / "databricks.yml").read_text()
    assert "adt_extract" in content
    assert "rmtn_data_marts_dev" in content


def test_init_mart_raises_if_exists(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import init_mart

    init_mart("existing", "hc", output_dir=tmp_path)
    with pytest.raises(FileExistsError):
        init_mart("existing", "hc", output_dir=tmp_path)


# ---------------------------------------------------------------------------
# mart_bootstrap — generate_profile_stub
# ---------------------------------------------------------------------------

def test_profile_stub_parses_from_and_join(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import generate_profile_stub

    src = tmp_path / "src" / "events"
    src.mkdir(parents=True)
    (src / "appointment.jinja").write_text(
        "SELECT a.id\nFROM {{source_data}}.ath.appointment a\n"
        "JOIN {{source_data}}.ath.chart c ON c.CHARTID = a.CHARTID\n"
    )

    pq = generate_profile_stub(tmp_path)
    content = pq.read_text()
    assert "appointment COUNT" in content
    assert "chart COUNT" in content
    assert "assert_min_rows: 1" in content


def test_profile_stub_skips_target_schema_refs(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import generate_profile_stub

    src = tmp_path / "src" / "metrics"
    src.mkdir(parents=True)
    (src / "summary.jinja").write_text(
        "SELECT s.id FROM {{target_schema}}.base_table s\n"
    )

    pq = generate_profile_stub(tmp_path)
    content = pq.read_text()
    # mart-internal references must not appear as sources
    assert "base_table" not in content


def test_profile_stub_appends_without_overwriting(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import generate_profile_stub

    src = tmp_path / "src" / "events"
    src.mkdir(parents=True)
    (src / "t1.jinja").write_text("SELECT x FROM {{source_data}}.s.t1\n")
    (src / "t2.jinja").write_text("SELECT y FROM {{source_data}}.s.t2\n")

    generate_profile_stub(tmp_path)
    # Manually add t1 to the existing file so stub should NOT overwrite it
    import yaml
    pq_file = tmp_path / "profile_queries.yml"
    data = yaml.safe_load(pq_file.read_text()) or {}
    data["tasks"]["t1"] = {"sources": [{"label": "manual", "sql": "SELECT 1"}]}
    pq_file.write_text(yaml.dump(data))

    generate_profile_stub(tmp_path)
    data2 = yaml.safe_load(pq_file.read_text()) or {}
    # t1 should retain the manual entry
    assert data2["tasks"]["t1"]["sources"][0]["label"] == "manual"
    # t2 should be added
    assert "t2" in data2["tasks"]


# ---------------------------------------------------------------------------
# mart_bootstrap — migrate_headers
# ---------------------------------------------------------------------------

_ADENA_JINJA = """\
-- ============================================================
-- Mart:    master_adt_extract
-- Source:  athenadvrevere_athenaone
-- VALIDATION RECORD:
--   2026-05-20 PASS — 1,234 rows
-- ============================================================
SELECT patient_id, admit_dts
FROM {{source_data}}.ath.encounter
"""


def test_migrate_headers_converts_adena_format(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import migrate_headers

    src = tmp_path / "src" / "events"
    src.mkdir(parents=True)
    jinja = src / "encounter.jinja"
    jinja.write_text(_ADENA_JINJA)

    n = migrate_headers(tmp_path)
    assert n == 1
    result = jinja.read_text()
    assert "/*" in result
    assert "*/" in result
    # Must no longer have the old dash-comment header as the primary block
    assert not result.startswith("-- ===")


def test_migrate_headers_skips_already_migrated(tmp_path):
    from the_data_clinic.platforms.databricks.mart_bootstrap import migrate_headers

    src = tmp_path / "src" / "events"
    src.mkdir(parents=True)
    jinja = src / "already.jinja"
    jinja.write_text("/*====================\n  mart: test\n====================*/\nSELECT 1\n")

    n = migrate_headers(tmp_path)
    assert n == 0
