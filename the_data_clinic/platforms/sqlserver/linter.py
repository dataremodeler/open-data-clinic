# SPDX-License-Identifier: MIT
"""T-SQL structural linter — deterministic, no external dependencies."""
from __future__ import annotations

import re

from ..base import LintResult, Severity

# Patterns that signal risky or non-portable T-SQL
_RULES: list[tuple[str, re.Pattern[str], Severity, str]] = [
    (
        "no-select-star",
        re.compile(r"\bSELECT\s+\*", re.IGNORECASE),
        Severity.WARNING,
        "SELECT * is fragile — list columns explicitly",
    ),
    (
        "no-nolock",
        re.compile(r"\bWITH\s*\(\s*NOLOCK\s*\)", re.IGNORECASE),
        Severity.WARNING,
        "NOLOCK can return dirty reads — use READ COMMITTED SNAPSHOT instead",
    ),
    (
        "no-top-without-order",
        re.compile(r"\bSELECT\s+TOP\b(?!.*\bORDER\s+BY\b)", re.IGNORECASE | re.DOTALL),
        Severity.WARNING,
        "TOP without ORDER BY returns arbitrary rows",
    ),
    (
        "no-implicit-conversion",
        re.compile(r"\bCONVERT\s*\(\s*VARCHAR\b", re.IGNORECASE),
        Severity.INFO,
        "CONVERT to VARCHAR without length can silently truncate",
    ),
    (
        "no-dynamic-sql-exec",
        re.compile(r"\bEXEC\s*\(", re.IGNORECASE),
        Severity.WARNING,
        "Dynamic EXEC — verify inputs are parameterised to avoid SQL injection",
    ),
]


def lint_tsql(sql: str) -> list[LintResult]:
    results: list[LintResult] = []
    for rule_id, pattern, severity, message in _RULES:
        for match in pattern.finditer(sql):
            line = sql[: match.start()].count("\n") + 1
            results.append(
                LintResult(message=message, severity=severity, rule=rule_id, line=line)
            )
    return results
