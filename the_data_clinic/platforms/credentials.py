# SPDX-License-Identifier: MIT
"""Config-to-connector translation + secret injection (substrate-rebuild Phase 7).

**The break this fixes** (rebuild-design handoff finding #3): configs speak
`workspace_url` / `warehouse_id` and hold **no token**; `DatabricksConnector.connect()`
reads `self._config["host"]` and `self._config["token"]` directly — a bare
`KeyError` on every resolved config today, because no config key is named
`host` or `token`. `AgentFactory._build_adapter` passed the raw resolved
config straight through to `get_connector`, so the live connect path has
never succeeded.

`build_connector_config()` is the fix: an alias map (config vocabulary ->
connector vocabulary) per platform, plus secret injection from an env var
**named by config, never held by config** (CLAUDE.md standing rule + the
`api_key_env` pattern already established for LLM providers; reuses the
`mart_deploy_pipeline` / `dab_runner` env-var-name precedent).
"""

from __future__ import annotations

import os
from typing import Any

__all__ = ["DEFAULT_TOKEN_ENV", "build_connector_config"]

# Default env var name per platform, used when the resolved config doesn't
# carry an explicit `token_env:` key. `DATABRICKS_TOKEN` matches the existing
# CLI/`mart_deploy_pipeline` precedent (see `cli.py`, `dab_runner.py`).
DEFAULT_TOKEN_ENV: dict[str, str] = {
    "databricks": "DATABRICKS_TOKEN",
    "sqlserver": "SQLSERVER_PASSWORD",
    "snowflake": "SNOWFLAKE_PASSWORD",
    "postgres": "PGPASSWORD",
}

# Alias map: resolved-config key -> connector-config key. Only databricks is
# load-tested this step (per the design doc); sqlserver/snowflake/postgres
# maps are defined by the same shape so the pattern generalises, but are not
# yet exercised against a real connector.
_ALIAS_MAP: dict[str, dict[str, str]] = {
    "databricks": {
        "workspace_url": "host",
        "warehouse_id": "warehouse_id",
        "catalog": "catalog",
        "schema": "schema",
        "timeout": "timeout",
        "ansi_mode": "ansi_mode",
    },
    "sqlserver": {
        "server": "server",
        "database": "database",
        "username": "username",
        "port": "port",
    },
    "snowflake": {
        "account": "account",
        "warehouse": "warehouse",
        "database": "database",
        "schema": "schema",
        "role": "role",
        "username": "username",
    },
    "postgres": {
        "host": "host",
        "port": "port",
        "database": "database",
        "username": "username",
    },
}


def build_connector_config(platform: str, resolved_cfg: dict[str, Any]) -> dict[str, Any]:
    """Translate a resolved (platform + client + sub_client) config into the
    shape a platform connector's `connect()` expects.

    1. Alias map: copies each source key present in `resolved_cfg` to its
       connector-vocabulary name (per-platform, see `_ALIAS_MAP`). Keys not
       present in `resolved_cfg` are simply absent from the output — no null
       defaults are ever injected (schema-backfill discipline).
    2. Secret injection from env, never from config: the token is read from
       `os.environ[resolved_cfg.get("token_env") or DEFAULT_TOKEN_ENV[platform]]`.
       If that env var is unset, **no `token` key is injected and no
       exception is raised here** — the connector's own `connect()` then
       fails with its own `KeyError`/auth error, which `AgentFactory._build_adapter`
       already catches and routes to stub mode. This is the graceful-degradation
       contract the factory docstring promises.

    Config files never contain secrets — they may name the env var
    (`token_env: SOME_VAR`) but never the value.
    """
    key = platform.lower()
    alias_map = _ALIAS_MAP.get(key, {})

    connector_cfg: dict[str, Any] = {}
    for source_key, dest_key in alias_map.items():
        if source_key in resolved_cfg:
            connector_cfg[dest_key] = resolved_cfg[source_key]

    token_env = resolved_cfg.get("token_env") or DEFAULT_TOKEN_ENV.get(key)
    if token_env:
        token = os.environ.get(token_env)
        if token is not None:
            connector_cfg["token"] = token

    return connector_cfg
