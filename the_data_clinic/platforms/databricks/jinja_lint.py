# SPDX-License-Identifier: MIT
"""SQL structural linter for Databricks DAB Jinja files.

Catches two classes of bugs that EXPLAIN and execution cannot detect:

  1. Implicit alias without comma — `sending_id   patient_nm` is parsed by
     Spark as `sending_id AS patient_nm`, silently dropping the next column.

  2. UNION branch column count mismatch — branches with different column
     counts fail at runtime; EXPLAIN resolves per-branch and misses the mismatch.

Run BEFORE jinja_validate (no connection needed — pure static analysis).

Ported from an internal DAB toolset and adapted to return TDC LintResult
types for integration with the DatabricksPipeline.

Usage:
    from the_data_clinic.platforms.databricks.jinja_lint import lint_file, lint_directory
    results = lint_file(Path("adt_master.jinja"))

    # Or via pipeline step 1 (runs automatically):
    from the_data_clinic.platforms.databricks.pipeline import DatabricksPipeline
"""
from __future__ import annotations

import re
from pathlib import Path

from ..base import LintResult, Severity

_KEYWORDS = {
    "select", "from", "where", "and", "or", "not", "in", "is", "null",
    "as", "on", "join", "left", "right", "inner", "outer", "full", "cross",
    "union", "all", "distinct", "group", "by", "order", "having", "limit",
    "with", "case", "when", "then", "else", "end", "over", "partition",
    "rows", "range", "between", "unbounded", "preceding", "following",
    "current", "row", "asc", "desc", "nulls", "first", "last",
    "cast", "try_cast", "coalesce", "nullif", "if", "iif", "iff",
    "exists", "any", "some", "insert", "update", "delete", "create",
    "drop", "table", "view", "int", "integer", "bigint", "smallint",
    "tinyint", "varchar", "string", "char", "boolean", "bool",
    "timestamp", "date", "double", "float", "decimal", "numeric",
    "array", "map", "struct", "interval", "day", "month", "year",
    "hour", "minute", "second", "using", "set", "into", "values",
    "explain", "describe", "show", "use", "database", "schema",
}


def _strip_jinja(sql: str) -> str:
    sql = re.sub(r"\{\{[^}]*\}\}", "JINJA_VAR", sql)
    sql = re.sub(r"\{%-?.*?-?%\}", " ", sql, flags=re.DOTALL)
    return sql


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), sql, flags=re.DOTALL)
    sql = re.sub(r"--[^\n]*", "", sql)
    return sql


def _strip_strings(sql: str) -> str:
    sql = re.sub(r"'[^']*'", "''", sql)
    sql = re.sub(r'"[^"]*"', '""', sql)
    sql = re.sub(r"`[^`]*`", "``", sql)
    return sql


def _preprocess(sql: str) -> str:
    return _strip_strings(_strip_comments(_strip_jinja(sql)))


_IDENTIFIER = r"[a-zA-Z_][a-zA-Z0-9_]*"
_IMPLICIT_ALIAS_RE = re.compile(
    rf"\b({_IDENTIFIER})(?:\t|\s{{2,}})({_IDENTIFIER})\b",
    re.IGNORECASE,
)


def _check_implicit_alias(sql: str) -> list[LintResult]:
    clean = _preprocess(sql)
    results: list[LintResult] = []
    for lineno, line in enumerate(clean.splitlines(), start=1):
        for m in _IMPLICIT_ALIAS_RE.finditer(line):
            first, second = m.group(1).lower(), m.group(2).lower()
            if first in _KEYWORDS or second in _KEYWORDS:
                continue
            before = line[: m.start()].upper().rstrip()
            if before.endswith("AS"):
                continue
            results.append(LintResult(
                message=(
                    f"'{m.group(1)}  {m.group(2)}' — two identifiers with no comma; "
                    f"Spark parses this as '{m.group(1)} AS {m.group(2)}', "
                    f"silently renaming the column and dropping the next one"
                ),
                severity=Severity.ERROR,
                rule="implicit-alias",
                line=lineno,
            ))
    return results


def _top_level_split(sql: str, pattern: re.Pattern) -> list[str]:
    parts: list[str] = []
    depth = 0
    last = 0
    i = 0
    upper = sql.upper()
    while i < len(sql):
        ch = sql[i]
        if ch == "(":
            depth += 1; i += 1; continue
        if ch == ")":
            depth -= 1; i += 1; continue
        if depth == 0:
            m = pattern.match(upper, i)
            if m:
                parts.append(sql[last: i])
                last = m.end()
                i = m.end()
                continue
        i += 1
    parts.append(sql[last:])
    return parts


def _extract_select_clause(branch: str) -> str | None:
    upper = branch.upper()
    sel_start = None
    depth = 0
    i = 0
    while i < len(upper):
        if upper[i] == "(":
            depth += 1; i += 1; continue
        if upper[i] == ")":
            depth -= 1; i += 1; continue
        if depth == 0 and upper[i:].startswith("SELECT"):
            sel_start = i + len("SELECT")
            break
        i += 1
    if sel_start is None:
        return None
    rest = branch[sel_start:]
    rest = re.sub(r"^\s*(DISTINCT|ALL)\s+", "", rest, flags=re.IGNORECASE)
    depth = 0
    i = 0
    upper_rest = rest.upper()
    while i < len(rest):
        if rest[i] == "(":
            depth += 1; i += 1; continue
        if rest[i] == ")":
            depth -= 1; i += 1; continue
        if depth == 0 and upper_rest[i:].startswith("FROM"):
            return rest[:i].strip()
        i += 1
    return rest.strip()


def _count_top_level_commas(clause: str) -> int:
    depth = 0
    count = 0
    for ch in clause:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            count += 1
    return count


_UNION_RE = re.compile(r"\bUNION(\s+ALL)?\b\s*", re.IGNORECASE)


def _check_union_column_count(sql: str) -> list[LintResult]:
    clean = _preprocess(sql)
    if not re.search(r"\bUNION\b", clean, re.IGNORECASE):
        return []
    branches = _top_level_split(clean, _UNION_RE)
    if len(branches) < 2:
        return []
    col_counts: list[tuple[int, int]] = []
    for idx, branch in enumerate(branches):
        clause = _extract_select_clause(branch.strip())
        if clause is None:
            continue
        col_counts.append((idx + 1, _count_top_level_commas(clause) + 1))
    if not col_counts:
        return []
    expected = col_counts[0][1]
    return [
        LintResult(
            message=(
                f"UNION branch {branch_num} has {count} columns, "
                f"branch 1 has {expected} — "
                f"Spark will fail at runtime with a schema mismatch"
            ),
            severity=Severity.ERROR,
            rule="union-column-mismatch",
        )
        for branch_num, count in col_counts[1:]
        if count != expected
    ]


def lint_sql(sql: str) -> list[LintResult]:
    """Lint raw SQL or Jinja template source. No connection required."""
    return _check_implicit_alias(sql) + _check_union_column_count(sql)


def lint_file(path: Path) -> list[LintResult]:
    return lint_sql(path.read_text(encoding="utf-8"))


def lint_directory(root: Path, pattern: str = "**/*.jinja") -> list[LintResult]:
    results: list[LintResult] = []
    for path in sorted(root.glob(pattern)):
        if ".INACTIVE" in path.name:
            continue
        results.extend(lint_file(path))
    return results
