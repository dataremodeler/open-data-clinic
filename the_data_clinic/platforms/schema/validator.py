# SPDX-License-Identifier: MIT
"""SchemaValidator — validates SQL against a SchemaIndex without a DB connection.

Catches unknown table references and table.column references statically.
Not a full SQL parser — uses targeted regex to find the most common error classes.
Designed for Databricks Spark SQL / T-SQL / Snowflake SQL.

Limitation: does not resolve aliases (SELECT a.col FROM long_name a) — alias
resolution requires a full parser. Unknown aliases are surfaced as INFO, not ERROR.
"""
from __future__ import annotations

import re

from ..base import LintResult, Severity
from .index import SchemaIndex

# Extracts table names from FROM and JOIN clauses (handles backtick and bracket quoting)
_FROM_PATTERN = re.compile(
    r"\b(?:FROM|JOIN)\s+[`\[]?([a-z0-9_.]+)[`\]]?",
    re.IGNORECASE,
)

# Extracts qualified column refs: table.column or schema.table.column
_QUALIFIED_COL = re.compile(
    r"\b([a-z0-9_]+)\.([a-z0-9_]+)\b",
    re.IGNORECASE,
)

# SQL keywords that look like table.column but aren't
_SQL_KEYWORDS = frozenset({
    "information_schema", "sys", "pg_catalog", "performance_schema",
    "select", "where", "from", "join", "on", "and", "or", "not",
    "null", "true", "false", "case", "when", "then", "else", "end",
    "count", "sum", "avg", "min", "max", "coalesce", "isnull", "nvl",
})


def validate_sql(sql: str, index: SchemaIndex) -> list[LintResult]:
    """Validate SQL against a SchemaIndex.

    Returns LintResult list. Empty list means no issues found.
    Works on raw SQL or Jinja-rendered SQL (pass after rendering or with
    dummy variable substitutions that preserve table/column names).
    """
    if len(index) == 0:
        return []  # empty index — nothing to validate against

    results: list[LintResult] = []
    referenced_tables: set[str] = set()

    # Step 1: find table references
    for match in _FROM_PATTERN.finditer(sql):
        raw = match.group(1)
        line = sql[: match.start()].count("\n") + 1
        # Strip catalog/schema prefix — check bare table name
        parts = raw.split(".")
        table = parts[-1].lower()
        full_ref = raw.lower()

        if full_ref in _SQL_KEYWORDS or table in _SQL_KEYWORDS:
            continue

        if not index.has_table(full_ref) and not index.has_table(table):
            results.append(
                LintResult(
                    message=f"Unknown table '{raw}' — not found in schema index",
                    severity=Severity.ERROR,
                    rule="schema-unknown-table",
                    line=line,
                )
            )
        else:
            referenced_tables.add(table if index.has_table(table) else full_ref)

    # Step 2: find qualified column refs (table.column)
    for match in _QUALIFIED_COL.finditer(sql):
        qualifier = match.group(1).lower()
        column = match.group(2).lower()
        line = sql[: match.start()].count("\n") + 1

        if qualifier in _SQL_KEYWORDS or column in _SQL_KEYWORDS:
            continue

        if index.has_table(qualifier):
            if not index.has_column(qualifier, column):
                results.append(
                    LintResult(
                        message=f"Unknown column '{column}' in table '{qualifier}'",
                        severity=Severity.ERROR,
                        rule="schema-unknown-column",
                        line=line,
                    )
                )
        elif qualifier not in referenced_tables:
            # Could be an alias — surface as INFO, not ERROR
            results.append(
                LintResult(
                    message=f"'{qualifier}.{column}' — '{qualifier}' not in schema index "
                            f"(may be a table alias; alias resolution requires runtime)",
                    severity=Severity.INFO,
                    rule="schema-possible-alias",
                    line=line,
                )
            )

    return results
