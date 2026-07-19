# SPDX-License-Identifier: MIT
"""Snowflake platform connector (driver-verified via fakes; not yet run against live Snowflake)."""
from __future__ import annotations

from typing import Any

from ..base import LintResult, PlatformConnector, QueryResult
from ..registry import register


@register("snowflake")
class SnowflakeConnector(PlatformConnector):
    """Connects to Snowflake via snowflake-connector-python.

    Config keys:
        account:    Snowflake account identifier (e.g. xy12345.us-east-1)
        user:       username
        password:   password (or use private_key_path for key-pair auth)
        warehouse:  virtual warehouse name
        database:   database name
        schema:     schema name
        role:       role (optional)
    """

    def connect(self) -> None:
        if self._conn is not None:
            return
        try:
            import snowflake.connector  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "snowflake-connector-python is required for Snowflake. "
                "Install with: pip install 'the-data-clinic[snowflake]'"
            ) from exc

        self._conn = snowflake.connector.connect(
            account=self._config["account"],
            user=self._config["user"],
            password=self._config.get("password"),
            warehouse=self._config.get("warehouse"),
            database=self._config.get("database"),
            schema=self._config.get("schema"),
            role=self._config.get("role"),
        )

    def disconnect(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def run_query(self, sql: str, params: dict[str, Any] | None = None) -> QueryResult:
        if self._conn is None:
            self.connect()
        import snowflake.connector  # type: ignore[import]

        cursor = self._conn.cursor(snowflake.connector.DictCursor)
        cursor.execute(sql, params or {})
        rows = cursor.fetchall()
        columns = [col[0] for col in cursor.description] if cursor.description else []
        return QueryResult(rows=[dict(r) for r in rows], columns=columns)

    def lint_sql(self, sql: str) -> list[LintResult]:
        return []  # Snowflake SQL linting not yet implemented
