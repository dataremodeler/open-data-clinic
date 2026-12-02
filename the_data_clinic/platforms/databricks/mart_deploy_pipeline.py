# SPDX-License-Identifier: MIT
"""MartDeployPipeline — full 7-step Databricks DAB deploy orchestrator.

Enforces the correct step order. A failure at any step stops the pipeline —
no job is submitted until the SQL is clean.

Pipeline:
  [1/7] jinja_lint         — static analysis (implicit alias, UNION mismatch)
  [2/7] jinja_validate     — full-DAG SQL validation + VIEW materialisation
  [3/7] bundle validate    — DAB structure check (databricks CLI)
  [4/7] bundle deploy      — upload files + register job (databricks CLI)
  [5/7] pre-wipe           — drop all objects in target schema
  [6/7] job run            — the mart framework executes, repair loop
  [7/7] post-run validate  — stats update (all tiers should PASS now)

Ported and substantially enhanced from an internal DAB toolset.
Uses TDC's own tools rather than calling back into upstream tooling.

Usage:
    from the_data_clinic.platforms.databricks.mart_deploy_pipeline import MartDeployPipeline

    pipeline = MartDeployPipeline(
        mart_path=Path("data_marts/ahrq_psi"),
        host="https://adb-xxx.azuredatabricks.net",
        token="dapiXXX",
        warehouse_id="f5bbc658073fdc91",
        dev_catalog="ahoh_data_marts_dev",
        source_catalog="ahoh_data_collections",
        source_marts_catalog="ahoh_data_marts_dev",
        target_schema="ahrq_psi",
        job_name="ahrq_psi",
    )
    report = pipeline.run()
    print(report.summary())
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from .connector import DatabricksConnector
from .dab_runner import DabRunner
from .dab_lint import lint_dab_conventions
from .jinja_lint import lint_directory
from .mart_validator import validate_mart, ValidationResult


@dataclass
class DeployStepResult:
    step: str
    number: int
    total: int
    passed: bool
    detail: str = ""
    duration_s: float = 0.0
    sub_results: list[Any] = field(default_factory=list)

    def __str__(self) -> str:
        icon = "✓" if self.passed else "✗"
        dur = f" ({self.duration_s:.1f}s)" if self.duration_s > 0 else ""
        detail = f" — {self.detail}" if self.detail else ""
        return f"[{icon}] [{self.number}/{self.total}] {self.step}{detail}{dur}"


@dataclass
class MartDeployReport:
    mart_name: str
    target: str
    steps: list[DeployStepResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(s.passed for s in self.steps if not s.detail.startswith("SKIPPED"))

    @property
    def last_failed_step(self) -> DeployStepResult | None:
        for s in self.steps:
            if not s.passed:
                return s
        return None

    def summary(self) -> str:
        sep = "─" * 60
        lines = [
            sep,
            f"  Mart:   {self.mart_name}",
            f"  Target: {self.target}",
            sep,
        ]
        for step in self.steps:
            lines.append(f"  {step}")
        lines.append(sep)
        if self.passed:
            lines.append(f"  DEPLOY COMPLETE — {self.mart_name} → {self.target}")
        else:
            failed = self.last_failed_step
            lines.append(f"  DEPLOY FAILED at step [{failed.number}/{failed.total}]: {failed.step}")
        lines.append(sep)
        return "\n".join(lines)


class MartDeployPipeline:
    """Orchestrates the full Databricks DAB deploy workflow.

    Parameters
    ----------
    mart_path          : Path to the data mart root directory
    host               : Databricks workspace URL
    token              : Personal access token or service principal secret
    warehouse_id       : SQL warehouse ID for validation queries
    dev_catalog        : Target Unity Catalog (dev environment)
    source_catalog     : Source data catalog
    source_marts_catalog : Source marts catalog
    target_schema      : Target schema name (e.g. 'ahrq_psi')
    job_name           : DAB job name (must match datamart.yml name)
    spark_version      : Optional Spark version for non-serverless bundles
    max_repairs        : Maximum repair attempts after job failure (default 10)
    poll_interval      : Seconds between job status polls (default 30)
    databricks_cli     : Path to databricks CLI binary (default 'databricks')
    """

    def __init__(
        self,
        mart_path: Path,
        host: str,
        token: str,
        warehouse_id: str,
        dev_catalog: str,
        source_catalog: str,
        source_marts_catalog: str,
        target_schema: str,
        job_name: str,
        spark_version: str | None = None,
        max_repairs: int = 10,
        poll_interval: int = 30,
        databricks_cli: str = "databricks",
    ) -> None:
        self.mart_path = Path(mart_path)
        self.host = host
        self.token = token
        self.warehouse_id = warehouse_id
        self.dev_catalog = dev_catalog
        self.source_catalog = source_catalog
        self.source_marts_catalog = source_marts_catalog
        self.target_schema = target_schema
        self.job_name = job_name
        self.spark_version = spark_version
        self.max_repairs = max_repairs
        self.poll_interval = poll_interval
        self.databricks_cli = databricks_cli

        self._connector: DatabricksConnector | None = None

    def _get_connector(self) -> DatabricksConnector:
        if self._connector is None:
            self._connector = DatabricksConnector({
                "host": self.host,
                "token": self.token,
                "warehouse_id": self.warehouse_id,
            })
            self._connector.connect()
        return self._connector

    def _run_subprocess(self, cmd: list[str]) -> tuple[bool, str]:
        """Run a subprocess command. Returns (success, output)."""
        env_prefix = {
            "DATABRICKS_HOST": self.host,
            "DATABRICKS_TOKEN": self.token,
        }
        import os
        env = {**os.environ, **env_prefix}
        result = subprocess.run(
            cmd, cwd=str(self.mart_path), env=env,
            capture_output=True, text=True,
        )
        output = (result.stdout + result.stderr).strip()
        return result.returncode == 0, output

    def _list_jobs(self, name: str | None = None) -> list[dict]:
        """List jobs via the 2.1 API, following pagination.

        Optional ``name`` applies the API's exact (case-insensitive) name
        filter. Returns [] on any non-OK response.
        """
        jobs: list[dict] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {"limit": 100}
            if name:
                params["name"] = name
            if page_token:
                params["page_token"] = page_token
            r = requests.get(
                f"{self.host.rstrip('/')}/api/2.1/jobs/list",
                headers={"Authorization": f"Bearer {self.token}"},
                params=params,
                timeout=30,
            )
            if not r.ok:
                return jobs
            body = r.json()
            jobs.extend(body.get("jobs", []))
            if not body.get("has_more"):
                break
            page_token = body.get("next_page_token")
            if not page_token:
                break
        return jobs

    @staticmethod
    def _job_display_name(job: dict) -> str:
        """Extract a job's display name (2.1 nests it under ``settings``)."""
        return (job.get("settings") or {}).get("name") or job.get("name") or ""

    def _find_job_id(self) -> int | None:
        """Resolve the deployed DAB job id by name.

        Tries an exact (case-insensitive) name match first — this covers
        prod / non-prefixed deploys. If nothing matches, falls back to a
        paginated scan matching DAB **dev-mode** renamed jobs of the form
        ``[dev <user>] <job_name>`` (dev mode prefixes the display name, so
        an exact lookup on the bare name misses the job and step 6 fails
        *after* the pre-wipe has already emptied the schema). A looser
        ``] <job_name>`` suffix match is the last resort.
        """
        # 1) Exact match — prod / non-prefixed bundles.
        exact = self._list_jobs(name=self.job_name)
        if exact:
            return exact[0]["job_id"]

        # 2) Dev-mode fallback: "[dev <user>] <job_name>", else "] <job_name>".
        dev_pat = re.compile(
            rf"^\[dev [^\]]+\]\s+{re.escape(self.job_name)}$", re.IGNORECASE
        )
        suffix = f"] {self.job_name}".lower()
        dev_match: int | None = None
        suffix_match: int | None = None
        for job in self._list_jobs():
            name = self._job_display_name(job)
            if dev_match is None and dev_pat.match(name):
                dev_match = job["job_id"]
            elif suffix_match is None and name.lower().endswith(suffix):
                suffix_match = job["job_id"]
        return dev_match if dev_match is not None else suffix_match

    def _validate_mart(
        self,
        materialize: bool = True,
        force_recreate: bool = False,
    ) -> list[ValidationResult]:
        connector = self._get_connector()
        return validate_mart(
            mart_path=self.mart_path,
            connector=connector,
            dev_catalog=self.dev_catalog,
            source_catalog=self.source_catalog,
            source_marts_catalog=self.source_marts_catalog,
            target_schema=self.target_schema,
            run_date=time.strftime("%Y-%m-%d"),
            materialize=materialize,
            force_recreate=force_recreate,
        )

    def run(
        self,
        skip_validate: bool = False,
        skip_post_validate: bool = False,
    ) -> MartDeployReport:
        """Run the full 7-step deploy pipeline.

        Parameters
        ----------
        skip_validate      : Skip step 2 (jinja_validate). Use for quick redeploys.
        skip_post_validate : Skip step 7 (post-run stats update).
        """
        total = 7 if not skip_post_validate else 6
        mart_name = self.mart_path.name
        target = f"{self.dev_catalog}.{self.target_schema}"
        report = MartDeployReport(mart_name=mart_name, target=target)

        def step(n: int, label: str) -> DeployStepResult:
            print(f"\n{'─' * 60}")
            print(f"[{n}/{total}] {label}")
            print(f"{'─' * 60}")
            return DeployStepResult(step=label, number=n, total=total, passed=True)

        def fail_step(sr: DeployStepResult, detail: str) -> DeployStepResult:
            sr.passed = False
            sr.detail = detail
            return sr

        # ── Step 1: jinja_lint + dab_lint ──────────────────────────────────
        # jinja_lint   — per-file SQL structural rules (implicit alias, UNION mismatch)
        # lint_dab_conventions  — mart-level rules: job name, config↔Jinja alignment,
        #                and dab-missing-depends-on (intra-mart SQL refs vs depends_on)
        t0 = time.time()
        sr = step(1, "jinja_lint + dab_lint — static analysis")
        src_dir = self.mart_path / "src"
        if src_dir.exists():
            issues = lint_directory(src_dir) + lint_dab_conventions(self.mart_path)
            blocking = [i for i in issues if i.is_blocking()]
            if blocking:
                sr = fail_step(sr, f"{len(blocking)} error(s): {blocking[0].message[:80]}")
                for i in blocking[:5]:
                    print(f"  ERROR  [{i.rule}] line {i.line}: {i.message}")
            else:
                print(f"  OK — {len(issues)} issue(s), 0 blocking")
        else:
            print(f"  WARN — src/ directory not found at {src_dir}")
        sr.duration_s = time.time() - t0
        report.steps.append(sr)
        if not sr.passed:
            return report

        # ── Step 2: jinja_validate ──────────────────────────────────────────
        # force_recreate=True: every task is dropped and re-executed from scratch
        # regardless of what already exists in the schema. Without this, tasks
        # whose targets exist from a prior run are marked PASS without executing,
        # masking missing depends_on declarations that only surface as race
        # conditions at Databricks job runtime. See the upstream issue tracker.
        # Note: force_recreate is NOT passed to step 7 (post-run stats, materialize=False)
        # — that pass reads the actual tables created by the job run.
        t0 = time.time()
        if skip_validate:
            sr = step(2, "jinja_validate — SKIPPED (--skip-validate)")
            sr.detail = "SKIPPED"
            print("  Skipped by flag.")
        else:
            sr = step(2, "jinja_validate — full-DAG SQL validation + VIEW materialisation")
            try:
                results = self._validate_mart(materialize=True, force_recreate=True)
                failed = [r for r in results if r.status == "FAIL"]
                passed = [r for r in results if r.status == "PASS"]
                if failed:
                    sr = fail_step(sr, f"{len(failed)} task(s) FAILED")
                    for r in failed[:3]:
                        print(f"  FAIL  {r.task_key}: {r.error[:80]}")
                else:
                    sr.detail = f"{len(passed)} PASS"
                    print(f"  OK — {len(passed)} task(s) PASS")
                sr.sub_results = results
            except Exception as exc:
                sr = fail_step(sr, str(exc)[:120])
        sr.duration_s = time.time() - t0
        report.steps.append(sr)
        if not sr.passed:
            return report

        # ── Step 3: bundle validate ─────────────────────────────────────────
        t0 = time.time()
        sr = step(3, "bundle validate")
        bundle_vars = [f"--var=spark_version={self.spark_version}"] if self.spark_version else []
        ok, output = self._run_subprocess([self.databricks_cli, "bundle", "validate"] + bundle_vars)
        if not ok:
            sr = fail_step(sr, "bundle validate failed")
            print(f"  {output[:300]}")
        else:
            print(f"  OK")
        sr.duration_s = time.time() - t0
        report.steps.append(sr)
        if not sr.passed:
            return report

        # ── Step 4: bundle deploy ───────────────────────────────────────────
        t0 = time.time()
        sr = step(4, "bundle deploy → dev")
        ok, output = self._run_subprocess(
            [self.databricks_cli, "bundle", "deploy", "--target", "dev"] + bundle_vars
        )
        if not ok:
            sr = fail_step(sr, "bundle deploy failed")
            print(f"  {output[:300]}")
        else:
            print(f"  OK")
        sr.duration_s = time.time() - t0
        report.steps.append(sr)
        if not sr.passed:
            return report

        # ── Step 5: pre-wipe ────────────────────────────────────────────────
        t0 = time.time()
        sr = step(5, f"pre-wipe — drop all objects in {target}")
        try:
            connector = self._get_connector()
            dropped = connector.drop_all_objects(self.dev_catalog, self.target_schema)
            sr.detail = f"{dropped} object(s) dropped"
            print(f"  {dropped} object(s) dropped")
        except Exception as exc:
            sr = fail_step(sr, str(exc)[:120])
        sr.duration_s = time.time() - t0
        report.steps.append(sr)
        if not sr.passed:
            return report

        # ── Step 6: job run ─────────────────────────────────────────────────
        t0 = time.time()
        sr = step(6, f"job run — {self.job_name}")
        job_id = self._find_job_id()
        if job_id is None:
            sr = fail_step(sr, f"Job '{self.job_name}' not found in workspace after deploy")
        else:
            print(f"  Job ID: {job_id}")
            runner = DabRunner(
                host=self.host,
                token=self.token,
                job_id=job_id,
                poll_interval=self.poll_interval,
                connector=self._get_connector(),
                dev_catalog=self.dev_catalog,
                target_schema=self.target_schema,
            )
            ok = runner.run(max_repairs=self.max_repairs, wipe=False)  # wipe done in step 5
            if not ok:
                sr = fail_step(sr, "Job run did not succeed — check task errors above")
        sr.duration_s = time.time() - t0
        report.steps.append(sr)
        if not sr.passed:
            return report

        # ── Step 7: post-run jinja_validate ─────────────────────────────────
        if not skip_post_validate:
            t0 = time.time()
            sr = step(7, "post-run jinja_validate — stats update")
            try:
                results = self._validate_mart(materialize=False)
                failed = [r for r in results if r.status == "FAIL"]
                if failed:
                    sr.detail = f"WARNING: {len(failed)} task(s) failed stats update"
                    print(f"  WARNING: {len(failed)} task(s) FAIL — check stats")
                else:
                    passed = [r for r in results if r.status == "PASS"]
                    sr.detail = f"{len(passed)} PASS"
                    print(f"  OK — {len(passed)} task(s) PASS")
                sr.sub_results = results
            except Exception as exc:
                sr.detail = f"WARNING: {exc!s:.100}"
            sr.duration_s = time.time() - t0
            report.steps.append(sr)

        return report
