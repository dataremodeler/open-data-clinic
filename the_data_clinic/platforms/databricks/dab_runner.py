# SPDX-License-Identifier: MIT
"""DAB job runner with pre-wipe and repair-loop.

Pre-wipe (default on):
    Drops every table and view in the target schema before submitting the job.
    Prevents DROP VIEW / DROP TABLE type conflicts from prior runs or
    jinja_validate VIEW materialisations.

Repair-run loop:
    After job completion, if any tasks failed, issues a repair run for only
    the failed tasks. Repeats up to max_repairs times. Tracks latest_repair_id
    correctly (Databricks API requires it for chained repairs).

Standard workflow position: Step 6 (after bundle deploy, before post-validate).

Ported from an internal DAB toolset and adapted to use TDC's
DatabricksConnector for the pre-wipe step.
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import requests

if TYPE_CHECKING:
    from .connector import DatabricksConnector

TERMINAL = {"SUCCESS", "FAILED", "CANCELLED", "INTERNAL_ERROR", "SKIPPED", "TIMEDOUT"}
FAILURE = {"FAILED", "INTERNAL_ERROR"}
TASK_FAIL = {"FAILED", "INTERNAL_ERROR", "TIMEDOUT"}
TASK_SKIP = {"SKIPPED", "UPSTREAM_FAILED", "UPSTREAM_CANCELED"}


class DabRunner:
    """Submit, poll, and repair-loop a Databricks Asset Bundle job.

    Args:
        host:           Databricks workspace URL
        token:          Personal access token or SP secret
        job_id:         Job ID to run
        poll_interval:  Seconds between status polls (default 30)
        dev_catalog:    Unity Catalog for pre-wipe (required for wipe)
        target_schema:  Schema for pre-wipe (required for wipe)
        connector:      TDC DatabricksConnector for pre-wipe SQL (optional)
    """

    def __init__(
        self,
        host: str,
        token: str,
        job_id: int,
        poll_interval: int = 30,
        dev_catalog: str | None = None,
        target_schema: str | None = None,
        connector: "DatabricksConnector | None" = None,
    ) -> None:
        self.host = host.rstrip("/")
        self.token = token
        self.job_id = job_id
        self.poll_interval = poll_interval
        self.dev_catalog = dev_catalog
        self.target_schema = target_schema
        self.connector = connector

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        r = requests.post(f"{self.host}{path}", json=body, headers=self._headers(), timeout=30)
        r.raise_for_status()
        return r.json()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        r = requests.get(f"{self.host}{path}", params=params, headers=self._headers(), timeout=30)
        r.raise_for_status()
        return r.json()

    def wipe_schema(self) -> int:
        """Drop all objects in dev_catalog.target_schema. Returns count dropped."""
        if not (self.connector and self.dev_catalog and self.target_schema):
            print("  [wipe] Skipping — connector/catalog/schema not configured")
            return 0
        return self.connector.drop_all_objects(self.dev_catalog, self.target_schema)

    def submit(self) -> int:
        result = self._post("/api/2.0/jobs/run-now", {"job_id": self.job_id})
        run_id = result["run_id"]
        print(f"  Submitted run {run_id}")
        return run_id

    def poll(self, run_id: int) -> dict[str, Any]:
        """Poll until terminal state. Returns final runs/get payload."""
        while True:
            data = self._get("/api/2.1/jobs/runs/get", {"run_id": run_id})
            state = data.get("state", {})
            lstate = state.get("life_cycle_state", "UNKNOWN")
            rstate = state.get("result_state", "")
            label = rstate or lstate
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            print(f"  {ts}  run {run_id}  {label}", flush=True)
            if lstate in TERMINAL:
                return data
            time.sleep(self.poll_interval)

    def _task_summary(self, run_data: dict[str, Any]) -> dict[str, str]:
        best: dict[str, tuple[int, str]] = {}
        for task in run_data.get("tasks", []):
            key = task.get("task_key", "?")
            attempt = task.get("attempt_number", 0)
            state = task.get("state", {})
            s = state.get("result_state") or state.get("life_cycle_state", "?")
            if key not in best or attempt > best[key][0]:
                best[key] = (attempt, s)
        return {k: v[1] for k, v in best.items()}

    def _print_task_summary(self, summary: dict[str, str]) -> None:
        failed = [k for k, v in summary.items() if v in TASK_FAIL]
        skipped = [k for k, v in summary.items() if v in TASK_SKIP]
        success = [k for k, v in summary.items() if v == "SUCCESS"]
        print(f"\n  Tasks: {len(success)} SUCCESS  {len(failed)} FAILED  {len(skipped)} SKIPPED")
        if failed:
            print("  Failed tasks:")
            for t in sorted(failed):
                print(f"    - {t}")

    def repair(self, run_id: int, latest_repair_id: int | None = None) -> int | None:
        """Issue a repair run for failed tasks. Returns new repair_run_id."""
        body: dict[str, Any] = {"run_id": run_id, "rerun_all_failed_tasks": True}
        if latest_repair_id is not None:
            body["latest_repair_id"] = latest_repair_id
        for attempt in range(6):
            try:
                result = self._post("/api/2.1/jobs/runs/repair", body)
                repair_run_id = result.get("repair_run_id")
                print(f"\n  Repair submitted — repair_run_id={repair_run_id}")
                return repair_run_id
            except requests.exceptions.HTTPError as e:
                body_json = e.response.json() if e.response is not None else {}
                msg = body_json.get("message", "")
                if e.response is not None and e.response.status_code == 400:
                    if "active" in msg.lower() or "repair" in msg.lower():
                        wait = 15 * (attempt + 1)
                        print(f"\n  Repair blocked ({msg}) — waiting {wait}s (attempt {attempt+1}/6)")
                        time.sleep(wait)
                        continue
                raise
        print("\n  Repair could not be submitted after retries.")
        return None

    def repair_and_poll(self, failed_run_id: int, max_repairs: int = 10) -> bool:
        """Repair an already-failed run without re-submitting or re-wiping."""
        print(f"\n[dab_runner] Repairing failed run {failed_run_id}")
        latest_repair_id: int | None = None
        for iteration in range(1, max_repairs + 1):
            new_repair_id = self.repair(failed_run_id, latest_repair_id=latest_repair_id)
            if new_repair_id is None:
                print("\n[dab_runner] Repair could not be submitted. Stopping.")
                return False
            if latest_repair_id is not None:
                latest_repair_id = new_repair_id
            print(f"\n[dab_runner] Polling repair {iteration}/{max_repairs} — run {failed_run_id}")
            final = self.poll(failed_run_id)
            state = final.get("state", {})
            result_state = state.get("result_state", state.get("life_cycle_state", "UNKNOWN"))
            summary = self._task_summary(final)
            self._print_task_summary(summary)
            if result_state == "SUCCESS":
                print(f"\n[dab_runner] SUCCESS after {iteration} repair(s).")
                return True
            if result_state not in FAILURE:
                print(f"\n[dab_runner] Terminal state '{result_state}' — not repairable.")
                return False
            failed = [k for k, v in summary.items() if v in TASK_FAIL]
            if not failed:
                print("\n[dab_runner] No repairable failed tasks. Stopping.")
                return False
            print(f"\n[dab_runner] {len(failed)} task(s) still failing — repair {iteration + 1}/{max_repairs}")
            time.sleep(5)
        print(f"\n[dab_runner] Max repairs ({max_repairs}) reached.")
        return False

    def run(
        self,
        run_id: int | None = None,
        max_repairs: int = 10,
        wipe: bool = True,
    ) -> bool:
        """Optionally wipe schema, submit (or join) a run, poll and repair-loop."""
        if wipe and run_id is None:
            print(f"\n[dab_runner] Pre-wipe: {self.dev_catalog}.{self.target_schema}")
            dropped = self.wipe_schema()
            print(f"  {dropped} object(s) dropped")

        latest_repair_id: int | None = None
        iteration = 0

        if run_id is None:
            print(f"\n[dab_runner] Submitting job {self.job_id}")
            run_id = self.submit()
        else:
            print(f"\n[dab_runner] Joining in-flight run {run_id}")

        while True:
            print(f"\n[dab_runner] Iteration {iteration} — polling run {run_id}")
            final = self.poll(run_id)
            state = final.get("state", {})
            result_state = state.get("result_state", state.get("life_cycle_state", "UNKNOWN"))
            summary = self._task_summary(final)
            self._print_task_summary(summary)
            if result_state == "SUCCESS":
                print(f"\n[dab_runner] SUCCESS after {iteration} repair(s).")
                return True
            if result_state not in FAILURE:
                print(f"\n[dab_runner] Terminal state '{result_state}' — not repairable.")
                return False
            if iteration >= max_repairs:
                print(f"\n[dab_runner] Max repairs ({max_repairs}) reached.")
                return False
            failed = [k for k, v in summary.items() if v in TASK_FAIL]
            if not failed:
                print("\n[dab_runner] No repairable failed tasks. Stopping.")
                return False
            print(f"\n[dab_runner] {len(failed)} failed task(s) — repair {iteration + 1}/{max_repairs}")
            new_repair_id = self.repair(run_id, latest_repair_id=latest_repair_id)
            if new_repair_id is not None:
                latest_repair_id = new_repair_id
            iteration += 1
            time.sleep(5)
