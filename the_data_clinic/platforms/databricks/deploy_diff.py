# SPDX-License-Identifier: MIT
"""deploy_diff — local vs deployed workspace comparison.

Catches stale deployed code (the root cause of the rawscorenbr VOID error).
Compares SHA-256 of local Jinja files against the workspace notebook source.

Usage:
    differ = DeployDiff(connector)
    diffs = differ.diff(local_dir=Path("mart/"), workspace_path="/Shared/mart")
    stale = [d for d in diffs if d.status == "stale"]
    if stale:
        print(f"{len(stale)} files are out of sync with deployed workspace")
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .connector import DatabricksConnector


@dataclass(frozen=True)
class FileDiff:
    local_path: Path
    workspace_path: str
    local_hash: str
    remote_hash: str | None        # None if file not found in workspace
    status: Literal["match", "stale", "missing"]

    def __str__(self) -> str:
        symbol = {"match": "✓", "stale": "!", "missing": "?"}.get(self.status, "?")
        return f"[{symbol}] {self.local_path.name} → {self.workspace_path}"


def _file_hash(content: str | bytes) -> str:
    if isinstance(content, str):
        content = content.encode()
    return hashlib.sha256(content).hexdigest()[:16]


class DeployDiff:
    """Compares local Jinja files against Databricks workspace notebooks."""

    def __init__(self, connector: "DatabricksConnector") -> None:
        self._connector = connector

    def diff(
        self,
        local_dir: Path,
        workspace_path: str,
        extensions: tuple[str, ...] = (".sql", ".jinja", ".sql.jinja"),
    ) -> list[FileDiff]:
        """Compare all matching files in local_dir against workspace_path.

        Args:
            local_dir: Local directory containing Jinja/SQL files.
            workspace_path: Databricks workspace path (e.g. /Shared/mart).
            extensions: File extensions to compare.

        Returns:
            List of FileDiff — one per local file found.
        """
        if self._connector._conn is None:
            self._connector.connect()

        results: list[FileDiff] = []
        local_files = [
            f for f in local_dir.rglob("*")
            if f.is_file() and any(str(f).endswith(ext) for ext in extensions)
        ]

        for local_path in sorted(local_files):
            relative = local_path.relative_to(local_dir)
            remote_path = f"{workspace_path.rstrip('/')}/{relative}"
            local_hash = _file_hash(local_path.read_text(encoding="utf-8"))
            remote_hash = self._fetch_remote_hash(remote_path)

            if remote_hash is None:
                status: Literal["match", "stale", "missing"] = "missing"
            elif local_hash == remote_hash:
                status = "match"
            else:
                status = "stale"

            results.append(FileDiff(
                local_path=local_path,
                workspace_path=remote_path,
                local_hash=local_hash,
                remote_hash=remote_hash,
                status=status,
            ))

        return results

    def _fetch_remote_hash(self, workspace_path: str) -> str | None:
        """Export notebook content from workspace and hash it."""
        try:
            export = self._connector._conn.workspace.export(workspace_path)
            content = export.content or ""
            return _file_hash(content)
        except Exception:
            return None

    def summary(self, diffs: list[FileDiff]) -> str:
        counts = {"match": 0, "stale": 0, "missing": 0}
        for d in diffs:
            counts[d.status] += 1
        parts = [f"{counts['match']} match"]
        if counts["stale"]:
            parts.append(f"{counts['stale']} STALE")
        if counts["missing"]:
            parts.append(f"{counts['missing']} missing")
        return "Deploy diff: " + ", ".join(parts)
