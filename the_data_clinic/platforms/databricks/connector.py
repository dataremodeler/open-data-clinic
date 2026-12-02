# SPDX-License-Identifier: MIT
"""Databricks platform connector."""
from __future__ import annotations

from typing import Any

from ..base import LintResult, PlatformConnector, QueryResult
from ..registry import register
from .jinja_validate import validate_jinja
from .dab_lint import lint_bundle


@register("databricks")
class DatabricksConnector(PlatformConnector):
    """Connects to Databricks via the databricks-sql-connector DBAPI.

    Config keys:
        host:          workspace URL (e.g. https://adb-xxx.azuredatabricks.net)
        token:         personal access token or service principal secret
        warehouse_id:  SQL warehouse ID for statement execution
        catalog:       Unity Catalog name (optional)
        schema:        default schema (optional)
        timeout:       query socket timeout seconds (default: 300)
        ansi_mode:     enforce ANSI SQL strictness (default: True)

    ANSI mode (default True):
        Opens the DBAPI connection with session_configuration={"ansi_mode":
        "true"}, so spark.sql.ansi.enabled is set for the whole connection. This
        matches Databricks serverless Job Clusters, where ANSI mode is enforced by
        default. Without it, a SQL Warehouse silently coerces bad CASTs to NULL
        and tolerates out-of-bounds array access while the job cluster throws
        CAST_INVALID_INPUT / INVALID_ARRAY_INDEX — causing jinja_validate to PASS
        on SQL that fails at job runtime. Set ansi_mode=False only when permissive
        casting is intentional (e.g. legacy mart code that relies on NULL coercion).

        The connection is opened via the databricks-sql-connector DBAPI rather than
        the SDK Statement Execution API: the Statement Execution API is stateless
        per-statement and never supported session_configuration (databricks-sdk
        0.110 removed the kwarg entirely), so ANSI mode cannot be enforced through
        it. The DBAPI connection is stateful and carries the session config.
    """

    def connect(self) -> None:
        if self._conn is not None:
            return
        try:
            from databricks import sql as dbsql  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "databricks-sql-connector is required for Databricks. "
                "Install with: pip install 'the-data-clinic[databricks]'"
            ) from exc

        self._warehouse_id = self._config["warehouse_id"]
        self._catalog = self._config.get("catalog")
        self._schema = self._config.get("schema")
        self._timeout = int(self._config.get("timeout", 300))
        self._ansi_mode: bool = bool(self._config.get("ansi_mode", True))

        # host may be given with or without the https:// scheme; the DBAPI wants a
        # bare hostname.
        host = str(self._config["host"]).replace("https://", "").replace("http://", "").rstrip("/")
        http_path = f"/sql/1.0/warehouses/{self._warehouse_id}"

        # session_configuration is per-connection and stateful — this is how ANSI
        # strictness is enforced to match the serverless job cluster.
        session_cfg = {"ansi_mode": "true"} if self._ansi_mode else None

        conn_kwargs: dict[str, Any] = {
            "server_hostname": host,
            "http_path": http_path,
            "access_token": self._config["token"],
            "_socket_timeout": self._timeout,
        }
        if session_cfg is not None:
            conn_kwargs["session_configuration"] = session_cfg
        if self._catalog:
            conn_kwargs["catalog"] = self._catalog
        if self._schema:
            conn_kwargs["schema"] = self._schema

        self._conn = dbsql.connect(**conn_kwargs)

    def disconnect(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None

    def run_query(self, sql: str, params: dict[str, Any] | None = None) -> QueryResult:
        if self._conn is None:
            self.connect()

        cursor = self._conn.cursor()
        try:
            if params:
                cursor.execute(sql, params)
            else:
                cursor.execute(sql)
            columns = [d[0] for d in cursor.description] if cursor.description else []
            rows: list[dict[str, Any]] = []
            if columns:
                for row in cursor.fetchall():
                    rows.append(dict(zip(columns, row)))
            return QueryResult(rows=rows, columns=columns)
        finally:
            cursor.close()

    def run_statement(self, sql: str) -> None:
        """Execute DDL/DML without returning rows. Raises on failure."""
        self.run_query(sql)

    def create_view(self, fqn: str, sql: str) -> None:
        """CREATE OR REPLACE VIEW at fqn using the given SELECT sql."""
        body = sql.rstrip().rstrip(";")
        self.run_statement(f"CREATE OR REPLACE VIEW {fqn} AS\n{body}")

    def list_objects(self, catalog: str, schema: str) -> set[str]:
        """Return set of table/view names in catalog.schema."""
        result = self.run_query(
            f"SELECT table_name FROM {catalog}.information_schema.tables "
            f"WHERE table_schema = '{schema}'"
        )
        return {row["table_name"] for row in result.rows}

    def count_rows(self, fqn: str) -> int:
        """COUNT(*) from an existing table or view by fully qualified name."""
        result = self.run_query(f"SELECT COUNT(*) AS cnt FROM {fqn}")
        return int(result.scalar() or 0)

    def drop_all_objects(self, catalog: str, schema: str) -> int:
        """Drop every table and view in catalog.schema. Returns count dropped."""
        result = self.run_query(
            f"SELECT table_name, table_type "
            f"FROM {catalog}.information_schema.tables "
            f"WHERE table_schema = '{schema}'"
        )
        count = 0
        for row in result.rows:
            name = row["table_name"]
            ttype = row.get("table_type", "")
            drop_type = "TABLE" if ttype in ("MANAGED", "EXTERNAL", "BASE TABLE") else "VIEW"
            try:
                self.run_statement(f"DROP {drop_type} IF EXISTS {catalog}.{schema}.{name}")
                count += 1
            except RuntimeError:
                other = "VIEW" if drop_type == "TABLE" else "TABLE"
                self.run_statement(f"DROP {other} IF EXISTS {catalog}.{schema}.{name}")
                count += 1
        return count

    def lint_sql(self, sql: str) -> list[LintResult]:
        return lint_bundle(sql) if sql.strip().startswith("{") else []

    def lint_jinja(self, template: str) -> list[LintResult]:
        return validate_jinja(template)

    def _test_sql(self) -> str:
        return "SELECT 1 AS n"
