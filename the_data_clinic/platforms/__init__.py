# SPDX-License-Identifier: MIT
"""Platform connectors — import triggers connector registration."""
from .base import LintResult, PlatformConnector, QueryResult, Severity
from .registry import get_connector, registered_platforms

# Import all connectors so they self-register via @register decorator
from .sqlserver import connector as _sqlserver  # noqa: F401
from .databricks import connector as _databricks  # noqa: F401
from .snowflake import connector as _snowflake  # noqa: F401
from .postgres import connector as _postgres  # noqa: F401

__all__ = [
    "LintResult",
    "PlatformConnector",
    "QueryResult",
    "Severity",
    "get_connector",
    "registered_platforms",
]
