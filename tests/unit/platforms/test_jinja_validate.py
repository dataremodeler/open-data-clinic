# SPDX-License-Identifier: MIT
"""Tests for Jinja2 template validator."""
import pytest
from the_data_clinic.platforms.databricks.jinja_validate import validate_jinja
from the_data_clinic.platforms.base import Severity


def test_valid_template_no_errors():
    template = "SELECT {{ patient_id }} FROM {{ table_name }}"
    results = validate_jinja(template)
    errors = [r for r in results if r.severity == Severity.ERROR]
    assert not errors


def test_unclosed_if_block():
    # Caught by jinja2 parser (jinja-syntax) when installed, or by structural
    # check (jinja-unclosed-block) when jinja2 is absent — either is an error.
    template = "{% if condition %} SELECT 1"
    results = validate_jinja(template)
    assert any(r.severity == Severity.ERROR for r in results)


def test_mismatched_end_block():
    # Same — jinja2 parser catches endfor/endif mismatch as a syntax error.
    template = "{% for x in items %} {{ x }} {% endif %}"
    results = validate_jinja(template)
    assert any(r.severity == Severity.ERROR for r in results)


def test_balanced_for_loop():
    template = "{% for item in items %} {{ item }} {% endfor %}"
    results = validate_jinja(template)
    errors = [r for r in results if r.severity == Severity.ERROR]
    assert not errors


def test_bare_null_flagged():
    template = "SELECT patient_id, NULL FROM encounters"
    results = validate_jinja(template)
    assert any(r.rule == "jinja-bare-null" for r in results)


def test_force_recreate_recorded():
    results = validate_jinja("SELECT 1", force_recreate=True)
    assert any(r.rule == "jinja-force-recreate" for r in results)


def test_force_recreate_false_not_recorded():
    results = validate_jinja("SELECT 1", force_recreate=False)
    assert not any(r.rule == "jinja-force-recreate" for r in results)
