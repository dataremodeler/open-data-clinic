# SPDX-License-Identifier: MIT
"""Abstract platform interface — all connectors implement this contract."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class LintResult:
    message: str
    severity: Severity = Severity.ERROR
    rule: str = ""
    line: int | None = None
    column: int | None = None

    def is_blocking(self) -> bool:
        return self.severity == Severity.ERROR


@dataclass
class QueryResult:
    rows: list[dict[str, Any]]
    columns: list[str]
    row_count: int = field(init=False)

    def __post_init__(self) -> None:
        self.row_count = len(self.rows)

    def scalar(self) -> Any:
        """Return single value from a single-row, single-column result."""
        if not self.rows:
            return None
        return next(iter(self.rows[0].values()))


class PlatformConnector(ABC):
    """Base class for all platform connectors.

    Subclasses must implement connect(), run_query(), and lint_sql().
    All connector state (credentials, connection objects) is instance-scoped.
    """

    platform_name: str = ""  # overridden in each subclass

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config
        self._conn: Any = None

    @abstractmethod
    def connect(self) -> None:
        """Establish connection. Idempotent — safe to call multiple times."""

    @abstractmethod
    def disconnect(self) -> None:
        """Close connection and release resources."""

    @abstractmethod
    def run_query(self, sql: str, params: dict[str, Any] | None = None) -> QueryResult:
        """Execute SQL and return results."""

    @abstractmethod
    def lint_sql(self, sql: str) -> list[LintResult]:
        """Check SQL for dialect-specific errors and warnings."""

    def test_connection(self) -> bool:
        """Attempt connect + trivial query. Returns True on success."""
        try:
            self.connect()
            self.run_query(self._test_sql())
            return True
        except Exception:
            return False
        finally:
            self.disconnect()

    def _test_sql(self) -> str:
        return "SELECT 1"

    def __enter__(self) -> "PlatformConnector":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.disconnect()
