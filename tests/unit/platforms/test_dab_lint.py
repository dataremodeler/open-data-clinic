# SPDX-License-Identifier: MIT
"""Tests for DAB bundle linter."""
import pytest
from pathlib import Path
from the_data_clinic.platforms.databricks.dab_lint import (
    lint_bundle,
    _extract_jinja_aliases,
    _check_config_column_matches_jinja_output,
    _check_intra_mart_deps_declared,
)
from the_data_clinic.platforms.base import Severity

_VALID_BUNDLE = """
bundle:
  name: my_project

targets:
  dev:
    mode: development
  prod:
    mode: production
"""

_MISSING_MODE = """
bundle:
  name: my_project

targets:
  dev:
    workspace:
      host: https://example.azuredatabricks.net
"""

_UNKNOWN_MODE = """
bundle:
  name: my_project

targets:
  dev:
    mode: experimental
"""


def test_valid_bundle_no_errors():
    results = lint_bundle(_VALID_BUNDLE)
    errors = [r for r in results if r.severity == Severity.ERROR]
    assert not errors


def test_missing_mode_flagged():
    results = lint_bundle(_MISSING_MODE)
    assert any(r.rule == "dab-target-missing-key" for r in results)


def test_unknown_mode_flagged():
    results = lint_bundle(_UNKNOWN_MODE)
    assert any(r.rule == "dab-unknown-mode" for r in results)


def test_missing_bundle_key():
    results = lint_bundle("targets:\n  dev:\n    mode: development\n")
    assert any(r.rule == "dab-missing-key" and "bundle" in r.message for r in results)


def test_invalid_yaml():
    results = lint_bundle("{{ not valid yaml }: }")
    assert any(r.rule == "dab-yaml-invalid" for r in results)


# ---------------------------------------------------------------------------
# _extract_jinja_aliases — CTE-aware alias extraction
# ---------------------------------------------------------------------------

def test_extract_simple_as_aliases(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("SELECT member_id AS MemberID, admit_dts AS AdmitDTS FROM src")
    assert _extract_jinja_aliases(jinja) == {"MemberID", "AdmitDTS"}


def test_extract_ignores_cte_internal_aliases(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("""
WITH cte AS (
    SELECT foo AS cte_alias FROM src
)
SELECT member_id AS MemberID FROM cte
""")
    aliases = _extract_jinja_aliases(jinja)
    assert "MemberID" in aliases
    assert "cte_alias" not in aliases


def test_extract_jinja_var_in_select(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("SELECT {{ source }}.col AS RealAlias FROM tbl")
    assert "RealAlias" in _extract_jinja_aliases(jinja)


def test_extract_missing_file_returns_empty(tmp_path):
    assert _extract_jinja_aliases(tmp_path / "nonexistent.jinja") == set()


def test_extract_implicit_qualified_reference(tmp_path):
    """`t.col` with no AS outputs a column named `col` (valid Spark SQL)."""
    jinja = tmp_path / "task.jinja"
    jinja.write_text(
        "SELECT sr.service_request_key, c.encounter_key, c.patient_key, "
        "sr.text AS blood_culture_nm FROM src AS sr JOIN cohort AS c ON TRUE"
    )
    assert _extract_jinja_aliases(jinja) == {
        "service_request_key", "encounter_key", "patient_key", "blood_culture_nm",
    }


def test_extract_alias_containing_from_substring(tmp_path):
    """A column named ..._from_... must not truncate the SELECT at its 'from'.

    Word-boundary guard: the substring 'FROM' inside
    `blood_culture_minutes_from_time_zero_nbr` is not the FROM clause.
    """
    jinja = tmp_path / "task.jinja"
    jinja.write_text(
        "SELECT\n"
        "    tz.encounter_key\n"
        "    ,CAST(x / 60 AS INT) AS blood_culture_minutes_from_time_zero_nbr\n"
        "    ,CASE WHEN a THEN 1 ELSE 0 END AS blood_culture_before_antibiotic_flg\n"
        "FROM src AS tz"
    )
    assert _extract_jinja_aliases(jinja) == {
        "encounter_key",
        "blood_culture_minutes_from_time_zero_nbr",
        "blood_culture_before_antibiotic_flg",
    }


def test_extract_ignores_select_substring_in_identifier(tmp_path):
    """A CTE named `selected_x` must not be mistaken for a top-level SELECT."""
    jinja = tmp_path / "task.jinja"
    jinja.write_text(
        "WITH selected_rows AS (SELECT foo AS cte_alias FROM src) "
        "SELECT s.member_id AS MemberID FROM selected_rows AS s"
    )
    aliases = _extract_jinja_aliases(jinja)
    assert "MemberID" in aliases
    assert "cte_alias" not in aliases


# ---------------------------------------------------------------------------
# _check_config_column_matches_jinja_output
# ---------------------------------------------------------------------------

def _write_config(path: Path, keys: list, columns: list) -> None:
    import yaml
    path.write_text(yaml.dump({
        "name": path.stem.replace(".config", ""),
        "code": {path.stem.replace(".config", ""): {"path": path.stem.replace(".config", "") + ".jinja"}},
        "target_object": {
            "target_name": path.stem.replace(".config", ""),
            "keys": keys,
            "columns": [{"column_name": c} for c in columns],
        },
    }))


def test_exact_match_no_findings(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("SELECT x AS member_id, y AS admit_dts FROM src")
    _write_config(tmp_path / "task.config.yml", keys=["member_id"], columns=["admit_dts"])
    results = _check_config_column_matches_jinja_output(tmp_path)
    assert not results


def test_pascal_case_key_vs_snake_alias_is_error(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("SELECT x AS member_id FROM src")
    _write_config(tmp_path / "task.config.yml", keys=["MemberID"], columns=[])
    results = _check_config_column_matches_jinja_output(tmp_path)
    assert any(r.rule == "config-column-matches-jinja-output" and r.severity == Severity.ERROR
               for r in results)
    assert any("MemberID" in r.message for r in results)


def test_pascal_case_column_vs_snake_alias_is_error(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("SELECT x AS member_id, y AS admit_dts FROM src")
    _write_config(tmp_path / "task.config.yml", keys=[], columns=["MemberID", "AdmitDTS"])
    results = _check_config_column_matches_jinja_output(tmp_path)
    errors = [r for r in results if r.rule == "config-column-matches-jinja-output"]
    assert len(errors) == 2
    names = {r.message.split("'")[1] for r in errors}
    assert names == {"MemberID", "AdmitDTS"}


def test_absent_name_not_just_case_mismatch(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("SELECT x AS completely_different FROM src")
    _write_config(tmp_path / "task.config.yml", keys=["MemberID"], columns=[])
    results = _check_config_column_matches_jinja_output(tmp_path)
    assert results
    assert "not found" in results[0].message


def test_no_config_columns_no_findings(tmp_path):
    jinja = tmp_path / "task.jinja"
    jinja.write_text("SELECT x AS member_id FROM src")
    import yaml
    (tmp_path / "task.config.yml").write_text(yaml.dump({
        "name": "task",
        "target_object": {"target_name": "task", "keys": [], "columns": []},
    }))
    results = _check_config_column_matches_jinja_output(tmp_path)
    assert not results


def test_no_jinja_file_skipped(tmp_path):
    _write_config(tmp_path / "task.config.yml", keys=["MemberID"], columns=[])
    results = _check_config_column_matches_jinja_output(tmp_path)
    assert not results


# ---------------------------------------------------------------------------
# _check_intra_mart_deps_declared — dab-missing-depends-on
#
# Background: Databricks runs tasks in parallel wherever the declared DAG
# allows. A task that references {{data_marts}}.{{target_schema}}.X in SQL
# but does not declare X's producing task in depends_on will race X at runtime
# and fail with TABLE_OR_VIEW_NOT_FOUND. jinja_validate cannot catch this
# because it runs serially and reuses stale schema objects. This rule catches
# the mismatch statically. See the upstream issue tracker.
# ---------------------------------------------------------------------------

import yaml as _yaml


def _make_mart(tmp_path, tasks: list[dict], src_files: dict[str, str]) -> Path:
    """Scaffold a minimal mart directory for depends_on tests.

    tasks      : list of job YAML task dicts (task_key, depends_on, ...)
    src_files  : mapping of relative path under src/ → file content
                 (e.g. "events/foo.jinja": "SELECT ...", "events/foo.config.yml": "...")
    Returns mart_root (tmp_path).
    """
    resources = tmp_path / "resources"
    resources.mkdir()
    job_yml = resources / "test_job.yml"
    job_yml.write_text(_yaml.dump({
        "resources": {
            "jobs": {
                "test_mart": {
                    "name": "test_mart",
                    "tasks": tasks,
                }
            }
        }
    }))

    src = tmp_path / "src"
    src.mkdir()
    for rel_path, content in src_files.items():
        p = src / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)

    return tmp_path


def _task(key: str, depends_on: list[str] | None = None) -> dict:
    """Build a minimal job YAML task dict."""
    t: dict = {"task_key": key}
    if depends_on is not None:
        t["depends_on"] = [{"task_key": d} for d in depends_on]
    return t


def _config(target_name: str, keys: list[str] | None = None) -> str:
    return _yaml.dump({
        "target_object": {
            "target_name": target_name,
            "keys": keys or [target_name + "_key"],
            "columns": [],
        }
    })


def test_missing_depends_on_flagged(tmp_path):
    """task_b references task_a's output in SQL but omits task_a from depends_on."""
    mart = _make_mart(
        tmp_path,
        tasks=[
            _task("task_a", depends_on=["start"]),
            _task("task_b", depends_on=["start"]),  # missing task_a
        ],
        src_files={
            "task_a.jinja": "SELECT id AS task_a_key FROM src",
            "task_a.config.yml": _config("task_a"),
            "task_b.jinja": (
                "SELECT b.id FROM {{data_marts}}.{{target_schema}}.task_a AS a "
                "JOIN other b ON b.id = a.id"
            ),
            "task_b.config.yml": _config("task_b"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    assert any(r.rule == "dab-missing-depends-on" and r.severity == Severity.ERROR
               for r in results), results
    assert any("task_a" in r.message and "task_b" in r.message for r in results)


def test_declared_depends_on_not_flagged(tmp_path):
    """task_b references task_a and correctly declares it in depends_on."""
    mart = _make_mart(
        tmp_path,
        tasks=[
            _task("task_a", depends_on=["start"]),
            _task("task_b", depends_on=["start", "task_a"]),  # correctly declared
        ],
        src_files={
            "task_a.jinja": "SELECT id AS task_a_key FROM src",
            "task_a.config.yml": _config("task_a"),
            "task_b.jinja": (
                "SELECT * FROM {{data_marts}}.{{target_schema}}.task_a"
            ),
            "task_b.config.yml": _config("task_b"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    assert not any(r.rule == "dab-missing-depends-on" for r in results), results


def test_transitive_depends_on_not_flagged(tmp_path):
    """task_c reaches task_a through task_b — no direct edge needed, no race.

    Databricks will not start task_c until its transitive upstream (task_a via
    task_b) has finished, so the table is guaranteed to exist. Marts rely on this
    (population__bundle_compliance reaches population__time_zero through rule__*),
    so a transitively-satisfied reference must not be flagged.
    """
    mart = _make_mart(
        tmp_path,
        tasks=[
            _task("task_a", depends_on=["start"]),
            _task("task_b", depends_on=["start", "task_a"]),
            _task("task_c", depends_on=["start", "task_b"]),  # reaches task_a via task_b
        ],
        src_files={
            "task_a.jinja": "SELECT id AS task_a_key FROM src",
            "task_a.config.yml": _config("task_a"),
            "task_b.jinja": "SELECT * FROM {{data_marts}}.{{target_schema}}.task_a",
            "task_b.config.yml": _config("task_b"),
            "task_c.jinja": "SELECT * FROM {{data_marts}}.{{target_schema}}.task_a",
            "task_c.config.yml": _config("task_c"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    assert not any(r.rule == "dab-missing-depends-on" for r in results), results


def test_unreachable_dep_still_flagged(tmp_path):
    """A referenced producing task not in the transitive closure is a real race."""
    mart = _make_mart(
        tmp_path,
        tasks=[
            _task("task_a", depends_on=["start"]),
            _task("task_b", depends_on=["start"]),
            _task("task_c", depends_on=["start", "task_b"]),  # task_a NOT reachable
        ],
        src_files={
            "task_a.jinja": "SELECT id AS task_a_key FROM src",
            "task_a.config.yml": _config("task_a"),
            "task_b.jinja": "SELECT id AS task_b_key FROM src",
            "task_b.config.yml": _config("task_b"),
            "task_c.jinja": "SELECT * FROM {{data_marts}}.{{target_schema}}.task_a",
            "task_c.config.yml": _config("task_c"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    assert any(r.rule == "dab-missing-depends-on" and "task_a" in r.message
               and "task_c" in r.message for r in results), results


def test_self_reference_not_flagged(tmp_path):
    """A task referencing its own target name is not a missing depends_on."""
    mart = _make_mart(
        tmp_path,
        tasks=[_task("task_a", depends_on=["start"])],
        src_files={
            "task_a.jinja": (
                "DROP VIEW IF EXISTS {{data_marts}}.{{target_schema}}.task_a; "
                "SELECT id AS task_a_key FROM src"
            ),
            "task_a.config.yml": _config("task_a"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    assert not any(r.rule == "dab-missing-depends-on" for r in results), results


def test_external_schema_ref_not_flagged(tmp_path):
    """References to {{data_marts}}.ahrq_reference.* are not intra-mart and are ignored."""
    mart = _make_mart(
        tmp_path,
        tasks=[_task("task_a", depends_on=["start"])],
        src_files={
            "task_a.jinja": (
                "SELECT * FROM {{data_marts}}.ahrq_reference.code_sets"
            ),
            "task_a.config.yml": _config("task_a"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    assert not any(r.rule == "dab-missing-depends-on" for r in results), results


def test_comment_only_ref_not_flagged(tmp_path):
    """A reference that appears only in a SQL comment is stripped and not flagged."""
    mart = _make_mart(
        tmp_path,
        tasks=[
            _task("task_a", depends_on=["start"]),
            _task("task_b", depends_on=["start"]),  # no task_a in deps
        ],
        src_files={
            "task_a.jinja": "SELECT id AS task_a_key FROM src",
            "task_a.config.yml": _config("task_a"),
            "task_b.jinja": (
                "/* deps:\n"
                "     - {{data_marts}}.{{target_schema}}.task_a\n"
                "*/\n"
                "-- also see {{data_marts}}.{{target_schema}}.task_a above\n"
                "SELECT id AS task_b_key FROM other_src"
            ),
            "task_b.config.yml": _config("task_b"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    assert not any(r.rule == "dab-missing-depends-on" for r in results), results


def test_no_job_yml_returns_empty(tmp_path):
    """No resources/*_job.yml → rule returns empty list, does not error."""
    (tmp_path / "src").mkdir()
    results = _check_intra_mart_deps_declared(tmp_path)
    assert results == []


def test_multiple_missing_deps_all_flagged(tmp_path):
    """task_c missing both task_a and task_b from depends_on — both flagged."""
    mart = _make_mart(
        tmp_path,
        tasks=[
            _task("task_a", depends_on=["start"]),
            _task("task_b", depends_on=["start"]),
            _task("task_c", depends_on=["start"]),  # missing both task_a and task_b
        ],
        src_files={
            "task_a.jinja": "SELECT id AS task_a_key FROM src",
            "task_a.config.yml": _config("task_a"),
            "task_b.jinja": "SELECT id AS task_b_key FROM src",
            "task_b.config.yml": _config("task_b"),
            "task_c.jinja": (
                "SELECT a.id, b.id "
                "FROM {{data_marts}}.{{target_schema}}.task_a a "
                "JOIN {{data_marts}}.{{target_schema}}.task_b b ON a.id = b.id"
            ),
            "task_c.config.yml": _config("task_c"),
        },
    )
    results = _check_intra_mart_deps_declared(mart)
    missing = [r for r in results if r.rule == "dab-missing-depends-on"]
    assert len(missing) == 2, missing
    mentioned = {r.message for r in missing}
    assert any("task_a" in m for m in mentioned)
    assert any("task_b" in m for m in mentioned)
