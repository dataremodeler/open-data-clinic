# SPDX-License-Identifier: MIT
"""jinja_profile — mandatory post-validate row-count gate.

Runs a rendered SQL on the live connector and asserts minimum row counts.
A zero-row result is ALWAYS wrong for event-tier Jinjas — flag it automatically.

Usage:
    profiler = JinjaProfiler(connector)
    result = profiler.profile(sql, assert_min_rows=1, tier="event")
    if not result.passed:
        raise RuntimeError(result.message)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..base import PlatformConnector


@dataclass
class ProfileResult:
    sql_preview: str   # first 120 chars of SQL for logging
    row_count: int
    passed: bool
    tier: str
    assert_min_rows: int
    message: str = ""
    error: str = ""    # set if query failed to execute

    @property
    def is_error(self) -> bool:
        return bool(self.error)


class JinjaProfiler:
    """Executes rendered SQL and validates row counts.

    Mandatory gate after jinja_validate PASS on event-tier Jinjas.
    'Event-tier' means any Jinja that processes encounter/event/fact rows
    (as opposed to dimension/lookup tables where zero rows might be valid).
    """

    # Minimum rows by tier — overridable per call
    TIER_DEFAULTS: dict[str, int] = {
        "event": 1,
        "fact": 1,
        "bridge": 1,
        "dimension": 0,   # dimensions can legitimately be empty in dev
        "lookup": 0,
    }

    def __init__(self, connector: "PlatformConnector") -> None:
        self._connector = connector

    def profile(
        self,
        sql: str,
        assert_min_rows: int | None = None,
        tier: str = "event",
        wrap_in_count: bool = True,
    ) -> ProfileResult:
        """Execute SQL and check row count.

        Args:
            sql: Rendered SQL to execute (no Jinja syntax).
            assert_min_rows: Minimum expected rows. None = use tier default.
            tier: Logical tier name — determines default min rows.
            wrap_in_count: If True, wraps sql in SELECT COUNT(*) FROM (...) AS _p
                for efficiency. If False, executes as-is and counts result rows.
        """
        min_rows = assert_min_rows if assert_min_rows is not None else self.TIER_DEFAULTS.get(tier, 1)
        preview = sql.strip()[:120].replace("\n", " ")

        try:
            if wrap_in_count:
                count_sql = f"SELECT COUNT(*) AS _row_count FROM (\n{sql}\n) AS _profile_cte"
                result = self._connector.run_query(count_sql)
                row_count = int(result.scalar() or 0)
            else:
                result = self._connector.run_query(sql)
                row_count = result.row_count
        except Exception as exc:
            return ProfileResult(
                sql_preview=preview,
                row_count=-1,
                passed=False,
                tier=tier,
                assert_min_rows=min_rows,
                error=str(exc),
                message=f"Profile query failed: {exc}",
            )

        passed = row_count >= min_rows
        message = (
            f"PASS — {row_count} rows (min {min_rows})"
            if passed
            else f"FAIL — {row_count} rows returned, expected >= {min_rows}. "
                 f"Zero-match on a {tier}-tier Jinja is always wrong."
        )
        return ProfileResult(
            sql_preview=preview,
            row_count=row_count,
            passed=passed,
            tier=tier,
            assert_min_rows=min_rows,
            message=message,
        )
