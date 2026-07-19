# SPDX-License-Identifier: MIT
"""Tests for build_connector_config (substrate-rebuild Phase 7)."""

from __future__ import annotations

from the_data_clinic.platforms.credentials import DEFAULT_TOKEN_ENV, build_connector_config


class TestDatabricksAliasMap:
    def test_workspace_url_aliases_to_host(self):
        cfg = build_connector_config("databricks", {"workspace_url": "https://foo.cloud"})
        assert cfg["host"] == "https://foo.cloud"
        assert "workspace_url" not in cfg

    def test_warehouse_id_catalog_schema_passthrough(self):
        resolved = {
            "workspace_url": "https://foo.cloud",
            "warehouse_id": "abc123",
            "catalog": "main",
            "schema": "clinical",
            "timeout": 120,
            "ansi_mode": True,
        }
        cfg = build_connector_config("databricks", resolved)
        assert cfg["warehouse_id"] == "abc123"
        assert cfg["catalog"] == "main"
        assert cfg["schema"] == "clinical"
        assert cfg["timeout"] == 120
        assert cfg["ansi_mode"] is True

    def test_only_present_keys_are_copied_no_null_defaults(self):
        cfg = build_connector_config("databricks", {"workspace_url": "https://foo.cloud"})
        assert "warehouse_id" not in cfg
        assert "catalog" not in cfg
        assert "timeout" not in cfg

    def test_unrelated_keys_are_dropped(self):
        cfg = build_connector_config(
            "databricks", {"workspace_url": "https://foo.cloud", "platform": "databricks"}
        )
        assert "platform" not in cfg

    def test_platform_key_case_insensitive(self):
        cfg = build_connector_config("Databricks", {"workspace_url": "https://foo.cloud"})
        assert cfg["host"] == "https://foo.cloud"

    def test_unknown_platform_returns_empty_alias_result(self):
        cfg = build_connector_config("unknown_platform", {"workspace_url": "https://foo.cloud"})
        assert cfg == {}


class TestTokenInjection:
    def test_token_injected_from_default_env_var(self, monkeypatch):
        monkeypatch.setenv("DATABRICKS_TOKEN", "secret-token-value")
        cfg = build_connector_config("databricks", {"workspace_url": "https://foo.cloud"})
        assert cfg["token"] == "secret-token-value"

    def test_token_injected_from_configured_token_env(self, monkeypatch):
        monkeypatch.setenv("CUSTOM_TOKEN_VAR", "custom-secret")
        cfg = build_connector_config(
            "databricks",
            {"workspace_url": "https://foo.cloud", "token_env": "CUSTOM_TOKEN_VAR"},
        )
        assert cfg["token"] == "custom-secret"

    def test_missing_env_var_no_token_no_raise(self, monkeypatch):
        monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
        cfg = build_connector_config("databricks", {"workspace_url": "https://foo.cloud"})
        assert "token" not in cfg

    def test_config_never_carries_the_secret_value_itself(self, monkeypatch):
        monkeypatch.setenv("DATABRICKS_TOKEN", "secret-token-value")
        resolved = {"workspace_url": "https://foo.cloud", "token": "should-be-ignored"}
        cfg = build_connector_config("databricks", resolved)
        # The env var wins — resolved config is never trusted as a secret
        # source even if a stray `token` key is present.
        assert cfg["token"] == "secret-token-value"

    def test_default_token_env_names(self):
        assert DEFAULT_TOKEN_ENV["databricks"] == "DATABRICKS_TOKEN"
        assert DEFAULT_TOKEN_ENV["sqlserver"] == "SQLSERVER_PASSWORD"
        assert DEFAULT_TOKEN_ENV["snowflake"] == "SNOWFLAKE_PASSWORD"
        assert DEFAULT_TOKEN_ENV["postgres"] == "PGPASSWORD"


class TestEmptyResolvedConfig:
    def test_empty_config_produces_empty_alias_output_and_no_raise(self, monkeypatch):
        monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
        cfg = build_connector_config("databricks", {})
        assert cfg == {}
