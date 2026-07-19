# SPDX-License-Identifier: MIT
"""SQL Server platform connector."""
from __future__ import annotations

from typing import Any

from ..base import LintResult, PlatformConnector, QueryResult, Severity
from ..registry import register
from .linter import lint_tsql


@register("sqlserver")
class SqlServerConnector(PlatformConnector):
    """Connects to SQL Server / Azure SQL via pyodbc.

    Config keys:
        server:   hostname or DSN
        database: database name
        username: SQL auth username (omit for Windows/AAD integrated)
        password: SQL auth password
        driver:   ODBC driver name (default: ODBC Driver 18 for SQL Server)
        encrypt:  yes|no (default: yes)
        timeout:  connection timeout seconds (default: 30)
    """

    def connect(self) -> None:
        if self._conn is not None:
            return
        try:
            import pyodbc  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "pyodbc is required for SQL Server. "
                "Install with: pip install 'the-data-clinic[sqlserver]'"
            ) from exc

        driver = self._config.get("driver", "ODBC Driver 18 for SQL Server")
        server = self._config["server"]
        database = self._config["database"]
        encrypt = self._config.get("encrypt", "yes")
        timeout = int(self._config.get("timeout", 30))

        if "username" in self._config:
            conn_str = (
                f"DRIVER={{{driver}}};"
                f"SERVER={server};"
                f"DATABASE={database};"
                f"UID={self._config['username']};"
                f"PWD={self._config['password']};"
                f"Encrypt={encrypt};"
            )
        else:
            conn_str = (
                f"DRIVER={{{driver}}};"
                f"SERVER={server};"
                f"DATABASE={database};"
                f"Trusted_Connection=yes;"
                f"Encrypt={encrypt};"
            )

        self._conn = pyodbc.connect(conn_str, timeout=timeout)

    def disconnect(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def run_query(self, sql: str, params: dict[str, Any] | None = None) -> QueryResult:
        if self._conn is None:
            self.connect()
        cursor = self._conn.cursor()
        cursor.execute(sql, list(params.values()) if params else [])
        columns = [col[0] for col in cursor.description] if cursor.description else []
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        return QueryResult(rows=rows, columns=columns)

    def lint_sql(self, sql: str) -> list[LintResult]:
        return lint_tsql(sql)

    def _test_sql(self) -> str:
        return "SELECT 1 AS n"
