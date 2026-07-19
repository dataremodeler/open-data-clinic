# SPDX-License-Identifier: MIT
"""Jinja2 template validator for Databricks DAB SQL templates.

Validates structural correctness without rendering — no values needed.

Pipeline position: Step 1 (zero connection cost). Always run before
jinja_validate would hit Databricks. Catches bare NULLs, block mismatches,
and syntax errors statically.

Use force_recreate=True to drop any existing TABLE and re-execute as a VIEW,
eliminating the blind spot where a stale TABLE masks a row-count bug.
"""
from __future__ import annotations

import re

from ..base import LintResult, Severity
from .dab_lint import lint_bundle as _lint_sql_static  # noqa: F401 — re-exported for pipeline

_BLOCK_TAG = re.compile(r"\{%[-]?\s*(\w+)")
_BLOCK_PAIRS = {"if": "endif", "for": "endfor", "block": "endblock", "macro": "endmacro"}

# Patterns that indicate likely bugs in Jinja SQL templates
_STATIC_RULES: list[tuple[str, re.Pattern[str], Severity, str]] = [
    (
        "jinja-bare-null",
        re.compile(r"(?<!\w)NULL(?!\s*\)|\s*,|\s*AS|\s*=|\s*<|\s*>|\s*AND|\s*OR|\s*THEN|\s*ELSE|\s*END|\s*--)", re.IGNORECASE),
        Severity.WARNING,
        "Bare NULL — verify this is intentional and not a missing variable reference",
    ),
    (
        "jinja-unquoted-variable",
        re.compile(r"=\s*\{\{\s*\w+\s*\}\}(?!\s*['\"])"),
        Severity.INFO,
        "Variable in equality comparison without quotes — ensure type matches column",
    ),
]


def validate_jinja(template: str, force_recreate: bool = False) -> list[LintResult]:
    """Return lint results for a Jinja2 template string.

    Args:
        template: Jinja2 template source text.
        force_recreate: When True, signals to the caller that any existing TABLE
            in the target schema should be dropped and re-created as a VIEW before
            row-count validation. Recorded as an INFO result so pipeline logs it.
            (Actual drop/recreate is performed by the Databricks connector, not here.)
    """
    results: list[LintResult] = []

    # Step 1a — static pattern rules (zero dependencies)
    for rule_id, pattern, severity, message in _STATIC_RULES:
        for match in pattern.finditer(template):
            line = template[: match.start()].count("\n") + 1
            results.append(LintResult(message=message, severity=severity, rule=rule_id, line=line))

    # Step 1b — Jinja2 parser (catches syntax errors and block mismatches)
    try:
        from jinja2 import Environment, TemplateSyntaxError  # type: ignore[import]
        env = Environment()
        try:
            env.parse(template)
        except TemplateSyntaxError as exc:
            results.append(
                LintResult(
                    message=f"Jinja2 syntax error: {exc.message}",
                    severity=Severity.ERROR,
                    rule="jinja-syntax",
                    line=exc.lineno,
                )
            )
            return results  # structural checks meaningless if syntax broken
    except ImportError:
        results.append(
            LintResult(
                message="jinja2 not installed — install it to enable full Jinja validation",
                severity=Severity.WARNING,
                rule="jinja-missing-dep",
            )
        )

    # Step 1c — block open/close balance (fallback when jinja2 absent)
    stack: list[tuple[str, int]] = []
    for match in _BLOCK_TAG.finditer(template):
        tag = match.group(1).lower()
        line = template[: match.start()].count("\n") + 1
        if tag in _BLOCK_PAIRS:
            stack.append((tag, line))
        elif tag.startswith("end"):
            expected_open = tag[3:]
            if stack and stack[-1][0] == expected_open:
                stack.pop()
            else:
                results.append(
                    LintResult(
                        message=f"Unexpected '{tag}' — no matching '{expected_open}' block open",
                        severity=Severity.ERROR,
                        rule="jinja-block-mismatch",
                        line=line,
                    )
                )
    for tag, line in stack:
        results.append(
            LintResult(
                message=f"Unclosed '{tag}' block",
                severity=Severity.ERROR,
                rule="jinja-unclosed-block",
                line=line,
            )
        )

    if force_recreate:
        results.append(
            LintResult(
                message="force_recreate=True — caller must drop existing TABLE before row-count validation",
                severity=Severity.INFO,
                rule="jinja-force-recreate",
            )
        )

    return results
