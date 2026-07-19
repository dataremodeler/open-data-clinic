# SPDX-License-Identifier: MIT
"""SchemaIndex — structured column catalog for static SQL validation.

Built once (from a connector, a YAML cache, or a dict) and consulted
for free. Eliminates DESCRIBE TABLE API calls for repeated validations.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    data_type: str = ""
    nullable: bool = True
    comment: str = ""


class SchemaIndex:
    """Immutable catalog: table_name → list of columns.

    All table and column names are lowercased for case-insensitive lookup.
    Supports dotted table names (catalog.schema.table) as well as bare names.
    """

    def __init__(self, tables: dict[str, list[ColumnInfo]]) -> None:
        self._tables: dict[str, list[ColumnInfo]] = {
            t.lower(): cols for t, cols in tables.items()
        }
        # Build column lookup: table → {col_name: ColumnInfo}
        self._col_index: dict[str, dict[str, ColumnInfo]] = {
            t: {c.name.lower(): c for c in cols}
            for t, cols in self._tables.items()
        }

    @classmethod
    def from_dict(cls, data: dict[str, list[dict[str, Any]]]) -> "SchemaIndex":
        """Build from a plain dict: {table: [{name, data_type, ...}, ...]}."""
        tables: dict[str, list[ColumnInfo]] = {}
        for table, cols in data.items():
            tables[table] = [
                ColumnInfo(
                    name=c["name"],
                    data_type=c.get("data_type", ""),
                    nullable=c.get("nullable", True),
                    comment=c.get("comment", ""),
                )
                for c in cols
            ]
        return cls(tables)

    @classmethod
    def from_yaml(cls, path: Path) -> "SchemaIndex":
        """Load from a YAML file (same format as to_dict output)."""
        import yaml
        with path.open() as f:
            data = yaml.safe_load(f) or {}
        return cls.from_dict(data.get("tables", data))

    @classmethod
    def empty(cls) -> "SchemaIndex":
        return cls({})

    def has_table(self, table: str) -> bool:
        return table.lower() in self._tables

    def has_column(self, table: str, column: str) -> bool:
        cols = self._col_index.get(table.lower(), {})
        return column.lower() in cols

    def get_column(self, table: str, column: str) -> ColumnInfo | None:
        return self._col_index.get(table.lower(), {}).get(column.lower())

    def get_columns(self, table: str) -> list[ColumnInfo]:
        return list(self._tables.get(table.lower(), []))

    def tables(self) -> list[str]:
        return sorted(self._tables)

    def merge(self, other: "SchemaIndex") -> "SchemaIndex":
        """Return a new index combining both. Other wins on conflict."""
        combined = dict(self._tables)
        combined.update(other._tables)
        return SchemaIndex({t: list(cols) for t, cols in combined.items()})

    def to_dict(self) -> dict[str, Any]:
        return {
            "tables": {
                table: [
                    {
                        "name": col.name,
                        "data_type": col.data_type,
                        "nullable": col.nullable,
                        **({"comment": col.comment} if col.comment else {}),
                    }
                    for col in cols
                ]
                for table, cols in self._tables.items()
            }
        }

    def __len__(self) -> int:
        return len(self._tables)

    def __repr__(self) -> str:
        return f"SchemaIndex({len(self)} tables)"
