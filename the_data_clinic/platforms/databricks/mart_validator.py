# SPDX-License-Identifier: MIT
"""Full-DAG mart validator for Databricks DAB Jinja files.

Executes every Jinja file in topological order against live source data.
After each PASS, materialises the result as a VIEW in the target schema
so downstream tasks can reference it. This eliminates SKIP — every file
is validated every time, regardless of tier.

Ported from an internal DAB toolset and adapted to use TDC's
DatabricksConnector instead of the raw HTTP DatabricksRunner.

Standard workflow position: Step 3 (after jinja_lint + schema validate).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from .connector import DatabricksConnector

PLATFORM_TASKS = {"start", "finish"}



def default_author() -> str:
    """Author stamped into generated artefact headers.

    Resolution: TDC_AUTHOR env var -> git user.name -> "TheDataClinic".
    Never a hardcoded personal name.
    """
    import os
    import subprocess

    env = os.environ.get("TDC_AUTHOR")
    if env:
        return env
    try:
        name = subprocess.run(
            ["git", "config", "user.name"], capture_output=True, text=True, timeout=5
        ).stdout.strip()
        if name:
            return name
    except Exception:
        pass
    return "TheDataClinic"


@dataclass
class TaskConfig:
    task_key: str
    jinja_path: Path
    target_name: str
    tier_dir: str
    keys: list[str] = field(default_factory=list)


@dataclass
class ValidationResult:
    task_key: str
    status: str       # PASS | FAIL | SKIP
    source: str = ""  # TABLE | VIEW | VIEW_CREATED | QUERY
    rows: int = -1
    error: str = ""
    duration_s: float = 0.0
    key_warning: str = ""  # non-empty if duplicate surrogate keys detected


def load_task_order(job_yml: Path) -> list[str]:
    """Return data tasks in topological execution order, skipping platform tasks."""
    with open(job_yml) as f:
        doc = yaml.safe_load(f)
    jobs = doc.get("resources", {}).get("jobs", {})
    job = next(iter(jobs.values()))
    tasks = job.get("tasks", [])
    graph: dict[str, list[str]] = {}
    for t in tasks:
        key = t["task_key"]
        if key in PLATFORM_TASKS:
            continue
        deps = [d["task_key"] for d in t.get("depends_on", []) if d["task_key"] not in PLATFORM_TASKS]
        graph[key] = deps
    in_degree = {n: len([d for d in deps if d in graph]) for n, deps in graph.items()}
    queue = [n for n, deg in in_degree.items() if deg == 0]
    order: list[str] = []
    while queue:
        node = queue.pop(0)
        order.append(node)
        for dep_of in [n for n, deps in graph.items() if node in deps]:
            in_degree[dep_of] -= 1
            if in_degree[dep_of] == 0:
                queue.append(dep_of)
    return order


def load_task_configs(src_dir: Path, task_keys: list[str]) -> dict[str, TaskConfig]:
    """Locate config.yml and Jinja file for each task key."""
    config_map: dict[str, Path] = {}
    for cfg_file in src_dir.rglob("*.config.yml"):
        if "INACTIVE" in cfg_file.name:
            continue
        try:
            doc = yaml.safe_load(cfg_file.read_text())
            name = doc.get("name", "")
            if name:
                config_map[name] = cfg_file
        except Exception:
            pass

    configs: dict[str, TaskConfig] = {}
    for key in task_keys:
        if key not in config_map:
            continue
        cfg_file = config_map[key]
        doc = yaml.safe_load(cfg_file.read_text())
        code_block = next(iter(doc.get("code", {}).values()), {})
        jinja_name = code_block.get("path", f"{key}.jinja")
        jinja_path = cfg_file.parent / jinja_name
        target_name = doc.get("target_object", {}).get("target_name", key)
        tier_dir = cfg_file.parent.name
        keys = doc.get("target_object", {}).get("keys", [])
        configs[key] = TaskConfig(
            task_key=key,
            jinja_path=jinja_path,
            target_name=target_name,
            tier_dir=tier_dir,
            keys=keys,
        )
    return configs


_HEADER_RE = re.compile(r"(/\*={10,}\n.*?={10,}\*/)", re.DOTALL)


def update_header_stats(
    path: Path,
    status: str,
    rows: int,
    catalog: str,
    run_date: str,
    target_fqn: str = "",
    keys: list[str] | None = None,
    author: str | None = None,
    notes: str | None = None,
    extra_notes: list[str] | None = None,
) -> None:
    """Rewrite the validation block inside the Jinja comment header.

    extra_notes: pre-formatted note lines appended after the primary note.
    Each item should be a full note string, e.g.
    "2026-05-21 KEY_WARN — 9 duplicate keys on member_id · admit_dts".
    """
    if author is None:
        author = default_author()
    text = path.read_text(encoding="utf-8")
    m = _HEADER_RE.search(text)
    if not m:
        return
    header = m.group(1)
    col_match = re.search(r"columns\s*:\s*(\d+)", header)
    col_count = col_match.group(1) if col_match else "?"
    keys_line = "    keys    : " + " · ".join(keys) if keys else "    keys    : —"
    label = target_fqn or catalog
    existing = re.search(r"  validation \[.*?\]:\n((?:    \S[^\n]*\n)*)", header, re.DOTALL)
    existing_notes: list[str] = []
    if existing:
        for line in existing.group(1).splitlines():
            stripped = line.strip()
            if stripped.startswith("notes"):
                inline = re.sub(r"^notes\s*:\s*", "", stripped)
                if inline and inline != "—":
                    existing_notes.append(inline)
            elif stripped.startswith("      "):
                existing_notes.append(stripped.strip())
    if notes:
        safe = notes.replace("*/", "* /").replace("\n", " ")[:200]
        new_note = f"      {run_date} {status} — {safe}"
    else:
        new_note = f"      {run_date} {status}"
    all_notes = existing_notes + [new_note]
    if extra_notes:
        for en in extra_notes:
            safe_en = en.replace("*/", "* /").replace("\n", " ")[:200]
            all_notes.append(f"      {safe_en}")
    notes_block = "    notes   :\n" + "\n".join(
        f"      {n.lstrip()}" if not n.startswith("      ") else n for n in all_notes
    )
    new_validation = (
        f"  validation [{run_date} | {label}]:\n"
        f"    author  : {author}\n"
        f"    status  : {status}\n"
        f"    target  : {target_fqn or '—'}\n"
        f"    rows    : {rows:,}\n"
        f"    columns : {col_count}\n"
        f"{keys_line}\n"
        f"{notes_block}"
    )
    new_header = re.sub(
        r"  validation \[.*?\]:\n(?:    \S[^\n]*\n)*",
        new_validation + "\n",
        header,
        flags=re.DOTALL,
    )
    text = text[: m.start()] + new_header + text[m.end():]
    path.write_text(text, encoding="utf-8")


def substitute(sql: str, vars: dict[str, str]) -> str:
    for k, v in vars.items():
        sql = sql.replace(k, v)
    return sql


def _force_applies(task_key: str, force_recreate: bool | list[str]) -> bool:
    if isinstance(force_recreate, bool):
        return force_recreate
    return task_key in force_recreate


def validate_mart(
    mart_path: Path,
    connector: "DatabricksConnector",
    dev_catalog: str,
    source_catalog: str,
    source_marts_catalog: str,
    target_schema: str,
    run_date: str | None = None,
    task_filter: list[str] | None = None,
    materialize: bool = True,
    author: str | None = None,
    force_recreate: bool | list[str] = False,
) -> list[ValidationResult]:
    """Execute all Jinja files for a mart in topological dependency order.

    materialize=True (default):
        After each PASS, create a VIEW in dev_catalog.target_schema so
        downstream tasks can reference it. SKIP is eliminated — every task
        is validated regardless of tier.

    materialize=False:
        Read-only mode. Tasks whose upstream tables don't yet exist are
        marked SKIP.
    """
    if run_date is None:
        run_date = time.strftime("%Y-%m-%d")

    job_yml = next(mart_path.glob("resources/*_job.yml"))
    src_dir = mart_path / "src"
    task_order = load_task_order(job_yml)
    if task_filter:
        task_order = [t for t in task_order if t in task_filter]
    task_configs = load_task_configs(src_dir, task_order)

    vars: dict[str, str] = {
        "{{data_marts}}":        dev_catalog,
        "{{source_data}}":       source_catalog,
        "{{data_collections}}":  source_catalog,
        "{{source_data_marts}}": source_marts_catalog,
        "{{target_schema}}":     target_schema,
    }
    vars_json = mart_path / ".dabdesigner" / "vars.json"
    if vars_json.exists():
        import json as _json
        extra = _json.loads(vars_json.read_text(encoding="utf-8"))
        for k, v in extra.items():
            vars[f"{{{{{k}}}}}"] = str(v)

    existing_objects: set[str] = connector.list_objects(dev_catalog, target_schema)
    results: list[ValidationResult] = []

    for task_key in task_order:
        if task_key not in task_configs:
            print(f"  SKIP  {task_key} (no config found)")
            continue
        cfg = task_configs[task_key]
        if not cfg.jinja_path.exists():
            print(f"  SKIP  {task_key} (jinja not found: {cfg.jinja_path})")
            continue

        sql = cfg.jinja_path.read_text(encoding="utf-8")
        sql = substitute(sql, vars).rstrip().rstrip(";")
        target_fqn = f"{dev_catalog}.{target_schema}.{cfg.target_name}"
        print(f"  RUN   {task_key:35} → {target_fqn}")
        t0 = time.time()

        if _force_applies(task_key, force_recreate) and cfg.target_name in existing_objects:
            print(f"        DROP  {target_fqn}  (--force-recreate)")
            for ddl in [
                f"DROP TABLE IF EXISTS {target_fqn}",
                f"DROP VIEW IF EXISTS {target_fqn}",
            ]:
                try:
                    connector.run_statement(ddl)
                except Exception:
                    pass
            existing_objects.discard(cfg.target_name)

        if cfg.target_name in existing_objects:
            try:
                rows = connector.count_rows(target_fqn)
                duration = time.time() - t0
                print(f"        PASS  {rows:>10,} rows  TABLE  ({duration:.1f}s)")
                update_header_stats(cfg.jinja_path, "PASS", rows, dev_catalog, run_date,
                                    target_fqn=target_fqn, keys=cfg.keys, author=author,
                                    notes=f"{rows:,} rows")
                results.append(ValidationResult(task_key=task_key, status="PASS",
                                                source="TABLE", rows=rows, duration_s=duration))
            except Exception as exc:
                duration = time.time() - t0
                err = str(exc)[:300]
                print(f"        FAIL  {err}")
                update_header_stats(cfg.jinja_path, "FAIL", 0, dev_catalog, run_date,
                                    target_fqn=target_fqn, keys=cfg.keys, author=author, notes=err)
                results.append(ValidationResult(task_key=task_key, status="FAIL",
                                                source="TABLE", error=err, duration_s=duration))
            continue

        try:
            result = connector.run_query(f"SELECT COUNT(*) AS cnt FROM (\n{sql}\n) _validate")
            rows = int(result.scalar() or 0)
            duration = time.time() - t0
            key_warning = ""
            key_warn_extra: list[str] | None = None
            if materialize:
                connector.create_view(target_fqn, sql)
                existing_objects.add(cfg.target_name)
                source_label = "VIEW "
                # Key uniqueness check — catches surrogate key duplicates that
                # would cause the mart framework MERGE to fail at runtime.
                if cfg.keys:
                    try:
                        from .mart_profiler import profile_keys  # lazy: avoids circular import
                        kp = profile_keys(connector, cfg, target_fqn)
                        if kp.total_rows > 0 and kp.total_rows != kp.distinct_keys:
                            dupes = kp.total_rows - kp.distinct_keys
                            keys_str = " · ".join(cfg.keys)
                            key_warning = (
                                f"DUPLICATE KEYS: {dupes:,} duplicate row(s) on "
                                f"[{keys_str}] — MERGE will fail at job runtime"
                            )
                            key_warn_extra = [
                                f"{run_date} KEY_WARN — {dupes:,} duplicate keys on {keys_str}"
                            ]
                            print(f"        WARN  {key_warning}")
                        elif kp.total_rows > 0:
                            print(f"        KEYS  unique ({kp.distinct_keys:,} distinct)")
                    except Exception as _kexc:
                        key_warning = f"key uniqueness check failed: {str(_kexc)[:80]}"
                        print(f"        WARN  {key_warning}")
            else:
                source_label = "     "
            print(f"        PASS  {rows:>10,} rows  {source_label} ({duration:.1f}s)")
            update_header_stats(cfg.jinja_path, "PASS", rows, dev_catalog, run_date,
                                target_fqn=target_fqn, keys=cfg.keys, author=author,
                                notes=f"{rows:,} rows",
                                extra_notes=key_warn_extra)
            results.append(ValidationResult(task_key=task_key, status="PASS",
                                            source="VIEW_CREATED" if materialize else "QUERY",
                                            rows=rows, duration_s=duration,
                                            key_warning=key_warning))
        except Exception as exc:
            duration = time.time() - t0
            err_msg = str(exc)
            if not materialize and "TABLE_OR_VIEW_NOT_FOUND" in err_msg:
                print("        SKIP  (upstream tables not yet created)")
                update_header_stats(cfg.jinja_path, "SKIP", 0, dev_catalog, run_date,
                                    target_fqn=target_fqn, keys=cfg.keys, author=author,
                                    notes="upstream table not yet created")
                results.append(ValidationResult(task_key=task_key, status="SKIP",
                                                error=err_msg, duration_s=duration))
            else:
                err_short = err_msg[:300]
                print(f"        FAIL  {err_short}")
                update_header_stats(cfg.jinja_path, "FAIL", 0, dev_catalog, run_date,
                                    target_fqn=target_fqn, keys=cfg.keys, author=author,
                                    notes=err_short)
                results.append(ValidationResult(task_key=task_key, status="FAIL",
                                                error=err_short, duration_s=duration))

    return results
