# SPDX-License-Identifier: MIT
"""Tests for DatabricksPipeline — no live connection needed."""
import pytest
from the_data_clinic.platforms.databricks.pipeline import DatabricksPipeline


_CLEAN_TEMPLATE = "SELECT patient_id, encounter_date FROM patient JOIN encounter USING (patient_id)"

_BROKEN_TEMPLATE = "{% if unclosed SELECT 1"


def test_pipeline_no_connector_all_steps_pass():
    pipeline = DatabricksPipeline()
    report = pipeline.run(_CLEAN_TEMPLATE, tier="event")
    assert report.passed, report.summary()
    assert len(report.steps) == 5


def test_pipeline_broken_jinja_stops_at_step_1():
    pipeline = DatabricksPipeline()
    report = pipeline.run(_BROKEN_TEMPLATE)
    assert not report.passed
    # Step 1 fails; pipeline short-circuits
    step1 = report.steps[0]
    assert not step1.passed
    assert any("jinja" in s.step.lower() for s in report.steps)


def test_pipeline_summary_contains_tier():
    pipeline = DatabricksPipeline()
    report = pipeline.run(_CLEAN_TEMPLATE, tier="event")
    assert "event" in report.summary()


def test_pipeline_bare_null_flagged_in_step1():
    template = "SELECT patient_id, NULL FROM patient"
    pipeline = DatabricksPipeline()
    report = pipeline.run(template, tier="dimension")
    step1 = report.steps[0]
    assert any(r.rule == "jinja-bare-null" for r in step1.issues)


def test_pipeline_schema_step_skipped_without_cache():
    pipeline = DatabricksPipeline()
    report = pipeline.run(_CLEAN_TEMPLATE)
    step2 = report.steps[1]
    assert "no cache" in step2.detail
