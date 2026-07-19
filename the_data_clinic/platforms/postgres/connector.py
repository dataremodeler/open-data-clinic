# SPDX-License-Identifier: MIT
"""PostgreSQL platform connector."""
from __future__ import annotations

from typing import Any

from ..base import LintResult, PlatformConnector, QueryResult
from ..registry import register


@register("postgres")
class PostgresConnector(PlatformConnector):
    """Connects to PostgreSQL (or DO Managed Postgres) via psycopg2.

    Read-only by design: the session is opened with
    `default_transaction_read_only=on`, so the server rejects any write
    regardless of what SQL reaches run_query().

    Config keys:
        host:       hostname
        port:       port (default: 5432)
        database:   database name
        username:   username
        password:   password
        sslmode:    require|verify-full|disable (default: require)
        timeout:    connection timeout seconds (default: 30)

    Note: psycopg2 is not in the default dependencies. Add it explicitly
    or install with: pip install psycopg2-binary
    """

    def connect(self) -> None:
        if self._conn is not None:
            return
        try:
            import psycopg2  # type: ignore[import]
            import psycopg2.extras  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "psycopg2 is required for PostgreSQL. "
                "Install with: pip install psycopg2-binary"
            ) from exc

        self._conn = psycopg2.connect(
            host=self._config["host"],
            port=int(self._config.get("port", 5432)),
            dbname=self._config["database"],
            user=self._config["username"],
            password=self._config["password"],
            sslmode=self._config.get("sslmode", "require"),
            connect_timeout=int(self._config.get("timeout", 30)),
            # Server-side read-only session: every transaction (including
            # autocommit single statements) rejects writes at the database,
            # independent of any client-side SQL guarding.
            options="-c default_transaction_read_only=on",
        )
        self._conn.autocommit = True

    def disconnect(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def run_query(self, sql: str, params: dict[str, Any] | None = None) -> QueryResult:
        if self._conn is None:
            self.connect()
        import psycopg2.extras  # type: ignore[import]
        with self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, list(params.values()) if params else None)
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            columns = [col.name for col in cur.description] if cur.description else []
        return QueryResult(rows=rows, columns=columns)

    def lint_sql(self, sql: str) -> list[LintResult]:
        return []  # PostgreSQL SQL linting not yet implemented
