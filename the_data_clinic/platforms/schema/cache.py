# SPDX-License-Identifier: MIT
"""SchemaCache — YAML-backed schema index with staleness detection.

Seeded once per deployment from a live connector; free on subsequent calls.
Typically gitignored (deployment-specific). Designed to sit at the mart root.

Usage:
    cache = SchemaCache(Path("schema_cache.yaml"))

    # Seed (one-time, needs connection)
    cache.update_from_connector(connector, tables=["patient", "encounter"])
    cache.save()

    # Subsequent sessions (free)
    if cache.is_stale(max_age_hours=24):
        cache.update_from_connector(...)
    index = cache.load()

    # Use index for static validation
    from the_data_clinic.platforms.schema.validator import validate_sql
    results = validate_sql(sql, index)
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .index import ColumnInfo, SchemaIndex

if TYPE_CHECKING:
    from ..base import PlatformConnector

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class SchemaCache:
    """YAML-backed schema cache. Thread-unsafe — single-process use only."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._data: dict[str, Any] = {}

    def load(self) -> SchemaIndex:
        """Load the cached SchemaIndex from disk. Returns empty index if absent."""
        if not self._path.exists():
            return SchemaIndex.empty()
        with self._path.open() as f:
            self._data = yaml.safe_load(f) or {}
        tables_raw = self._data.get("tables", {})
        return SchemaIndex.from_dict(tables_raw)

    def save(self) -> None:
        """Write current cache state to disk."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("w") as f:
            yaml.dump(self._data, f, default_flow_style=False, sort_keys=True)

    def update(self, table: str, columns: list[ColumnInfo]) -> None:
        """Add or replace a table's column list in the cache."""
        self._data.setdefault("tables", {})[table.lower()] = [
            {
                "name": c.name,
                "data_type": c.data_type,
                "nullable": c.nullable,
                **({"comment": c.comment} if c.comment else {}),
            }
            for c in columns
        ]
        self._data["updated_at"] = datetime.now(timezone.utc).strftime(_TIMESTAMP_FORMAT)
        self._data.setdefault("table_hashes", {})[table.lower()] = self._hash_columns(columns)

    def update_from_connector(
        self,
        connector: "PlatformConnector",
        tables: list[str],
    ) -> SchemaIndex:
        """Describe each table via the connector and update the cache.

        Uses DESCRIBE TABLE (Databricks/Spark) or information_schema (SQL Server/Postgres).
        Returns the resulting SchemaIndex.
        """
        for table in tables:
            try:
                result = connector.run_query(f"DESCRIBE TABLE {table}")
                columns = [
                    ColumnInfo(
                        name=row.get("col_name", row.get("column_name", "")),
                        data_type=row.get("data_type", row.get("data_type_name", "")),
                        nullable=row.get("nullable", row.get("is_nullable", "YES")) != "NO",
                        comment=row.get("comment", ""),
                    )
                    for row in result.rows
                    if row.get("col_name") and not str(row.get("col_name", "")).startswith("#")
                ]
                self.update(table, columns)
            except Exception as exc:
                self._data.setdefault("errors", {})[table] = str(exc)
        return self.load()

    def is_stale(self, max_age_hours: int = 24) -> bool:
        """Return True if cache is absent or older than max_age_hours."""
        if not self._path.exists():
            return True
        if not self._data:
            self.load()
        updated = self._data.get("updated_at")
        if not updated:
            return True
        try:
            ts = datetime.strptime(updated, _TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - ts).total_seconds() / 3600
            return age > max_age_hours
        except ValueError:
            return True

    def table_hash(self, table: str) -> str | None:
        """Return stored column hash for a table (for change detection)."""
        return self._data.get("table_hashes", {}).get(table.lower())

    @staticmethod
    def _hash_columns(columns: list[ColumnInfo]) -> str:
        content = ";".join(f"{c.name}:{c.data_type}" for c in columns)
        return hashlib.sha256(content.encode()).hexdigest()[:12]
