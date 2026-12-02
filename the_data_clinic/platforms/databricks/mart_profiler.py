# SPDX-License-Identifier: MIT
"""Mart profiler for Databricks DAB materialised objects.

Run AFTER validate_mart — VIEWs or TABLEs must already exist.

Two passes per task:
  Pass 1 — Key profile: total rows, distinct key count, null key rows, unique flag.
  Pass 2 — Source + join queries from profile_queries.yml sidecar (optional).

Writes profile blocks back into Jinja comment headers and generates
a markdown profile report at mart root.

Ported from an internal DAB toolset and adapted to use TDC's
DatabricksConnector.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .mart_validator import TaskConfig, default_author, load_task_configs, load_task_order

if TYPE_CHECKING:
    from .connector import DatabricksConnector


@dataclass
class KeyProfile:
    total_rows: int
    distinct_keys: int
    null_key_rows: int

    @property
    def unique(self) -> bool:
        return self.total_rows == self.distinct_keys

    @property
    def unique_label(self) -> str:
        return "YES" if self.unique else f"NO  ({self.total_rows - self.distinct_keys:,} duplicates)"


@dataclass
class SourceQueryResult:
    label: str
    columns: list[str]
    values: list[str]
    error: str = ""
    assertion_failed: bool = False
    assertion_msg: str = ""


@dataclass
class MartProfileResult:
    task_key: str
    target_fqn: str
    key_profile: KeyProfile | None = None
    source_results: list[SourceQueryResult] = field(default_factory=list)
    join_results: list[SourceQueryResult] = field(default_factory=list)
    error: str = ""


def profile_keys(
    connector: "DatabricksConnector",
    cfg: TaskConfig,
    fqn: str,
) -> KeyProfile:
    if not cfg.keys:
        return KeyProfile(total_rows=0, distinct_keys=0, null_key_rows=0)

    keys = cfg.keys
    null_expr = " OR ".join(f"CAST({k} AS STRING) IS NULL" for k in keys)
    total = int(connector.run_query(f"SELECT COUNT(*) AS cnt FROM {fqn}").scalar() or 0)
    distinct = int(connector.run_query(
        f"SELECT COUNT(*) AS cnt FROM (SELECT DISTINCT {', '.join(keys)} FROM {fqn}) _d"
    ).scalar() or 0)
    nulls = int(connector.run_query(
        f"SELECT SUM(CASE WHEN {null_expr} THEN 1 ELSE 0 END) AS cnt FROM {fqn}"
    ).scalar() or 0)
    return KeyProfile(total_rows=total, distinct_keys=distinct, null_key_rows=nulls)


def run_query_list(
    connector: "DatabricksConnector",
    queries: list[dict[str, Any]],
) -> list[SourceQueryResult]:
    results: list[SourceQueryResult] = []
    for q in queries:
        label = q.get("label", "?")
        sql = q.get("sql", "")
        assert_min = q.get("assert_min_rows")
        assert_max = q.get("assert_max_rows")
        try:
            qr = connector.run_query(sql)
            vals = [str(v) for v in qr.rows[0].values()] if qr.rows else []
            sr = SourceQueryResult(label=label, columns=qr.columns, values=vals)
            if vals and (assert_min is not None or assert_max is not None):
                try:
                    first = int(float(vals[0]))
                    if assert_min is not None and first < assert_min:
                        sr.assertion_failed = True
                        sr.assertion_msg = f"ASSERT FAIL: expected >= {assert_min:,}, got {first:,}"
                    if assert_max is not None and first > assert_max:
                        sr.assertion_failed = True
                        sr.assertion_msg = f"ASSERT FAIL: expected <= {assert_max:,}, got {first:,}"
                except (ValueError, TypeError):
                    pass
            results.append(sr)
        except Exception as exc:
            results.append(SourceQueryResult(label=label, columns=[], values=[], error=str(exc)[:200]))
    return results


_HEADER_RE = re.compile(r"(/\*={10,}\n.*?={10,}\*/)", re.DOTALL)
_PROFILE_BLOCK_RE = re.compile(r"  profile \[.*?\]:\n(?:    \S[^\n]*\n)*", re.DOTALL)


def update_header_profile(
    path: Path,
    run_date: str,
    target_fqn: str,
    kp: KeyProfile,
    author: str | None = None,
) -> None:
    if author is None:
        author = default_author()
    text = path.read_text(encoding="utf-8")
    m = _HEADER_RE.search(text)
    if not m:
        return
    block = (
        f"  profile [{run_date} | {target_fqn}]:\n"
        f"    author       : {author}\n"
        f"    total_rows   : {kp.total_rows:,}\n"
        f"    distinct_keys: {kp.distinct_keys:,}\n"
        f"    unique_keys  : {kp.unique_label}\n"
        f"    null_key_rows: {kp.null_key_rows:,}\n"
    )
    header = m.group(1)
    if _PROFILE_BLOCK_RE.search(header):
        new_header = _PROFILE_BLOCK_RE.sub(block, header)
    else:
        new_header = re.sub(
            r"(  validation \[.*?\]:\n(?:    \S[^\n]*\n)*)",
            r"\1" + block,
            header,
            flags=re.DOTALL,
        )
    text = text[: m.start()] + new_header + text[m.end():]
    path.write_text(text, encoding="utf-8")


def write_profile_report(
    mart_path: Path,
    results: list[MartProfileResult],
    run_date: str,
) -> Path:
    lines = [
        "# Jinja Profile Report",
        "",
        f"**Mart:** `{mart_path.name}`  ",
        f"**Run:** {run_date}",
        "",
    ]
    for r in results:
        lines.append(f"## {r.task_key}")
        lines.append(f"Target: `{r.target_fqn}`")
        lines.append("")
        if r.error:
            lines.append(f"**ERROR:** {r.error}")
            lines.append("")
            continue
        if r.key_profile:
            kp = r.key_profile
            lines += [
                "### Key Profile",
                "| Metric | Value |",
                "|--------|-------|",
                f"| Total rows | {kp.total_rows:,} |",
                f"| Distinct keys | {kp.distinct_keys:,} |",
                f"| Unique | {kp.unique_label} |",
                f"| Null key rows | {kp.null_key_rows:,} |",
                "",
            ]
        for section_label, section_results in [("Source Counts", r.source_results), ("Join Match Rates", r.join_results)]:
            if section_results:
                lines.append(f"### {section_label}")
                for sr in section_results:
                    if sr.error:
                        lines.append(f"- **{sr.label}:** ERROR — {sr.error}")
                    else:
                        pairs = ", ".join(f"{c}={v}" for c, v in zip(sr.columns, sr.values))
                        flag = f" — ⚠ **{sr.assertion_msg}**" if sr.assertion_failed else ""
                        lines.append(f"- **{sr.label}:** {pairs}{flag}")
                lines.append("")
    out = mart_path / "profile_report.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def profile_mart(
    mart_path: Path,
    connector: "DatabricksConnector",
    dev_catalog: str,
    source_catalog: str,
    source_marts_catalog: str,
    target_schema: str,
    run_date: str | None = None,
    task_filter: list[str] | None = None,
    update_headers: bool = True,
    author: str | None = None,
) -> list[MartProfileResult]:
    """Profile all materialised objects in a mart (key uniqueness + custom queries)."""
    if run_date is None:
        run_date = time.strftime("%Y-%m-%d")

    job_yml = next(mart_path.glob("resources/*_job.yml"))
    src_dir = mart_path / "src"
    task_order = load_task_order(job_yml)
    if task_filter:
        task_order = [t for t in task_order if t in task_filter]
    task_configs = load_task_configs(src_dir, task_order)

    pq_file = mart_path / "profile_queries.yml"
    profile_queries: dict[str, Any] = yaml.safe_load(pq_file.read_text()) if pq_file.exists() else {}

    results: list[MartProfileResult] = []
    for task_key in task_order:
        if task_key not in task_configs:
            print(f"  SKIP  {task_key} (no config)")
            continue
        cfg = task_configs[task_key]
        fqn = f"{dev_catalog}.{target_schema}.{cfg.target_name}"
        print(f"  PROFILE  {task_key:35} → {fqn}")
        result = MartProfileResult(task_key=task_key, target_fqn=fqn)
        try:
            kp = profile_keys(connector, cfg, fqn)
            result.key_profile = kp
            unique_str = "UNIQUE" if kp.unique else f"NOT UNIQUE ({kp.total_rows - kp.distinct_keys:,} dupes)"
            print(f"           keys    : {unique_str}  |  rows={kp.total_rows:,}  distinct={kp.distinct_keys:,}  nulls={kp.null_key_rows:,}")
        except Exception as exc:
            result.error = str(exc)[:300]
            print(f"           FAIL    : {result.error}")
            results.append(result)
            continue

        task_queries = profile_queries.get("tasks", {}).get(task_key, {})
        if task_queries:
            result.source_results = run_query_list(connector, task_queries.get("sources", []))
            result.join_results = run_query_list(connector, task_queries.get("joins", []))

        if update_headers and cfg.jinja_path.exists() and result.key_profile:
            update_header_profile(cfg.jinja_path, run_date, fqn, result.key_profile, author=author)
        results.append(result)

    return results
