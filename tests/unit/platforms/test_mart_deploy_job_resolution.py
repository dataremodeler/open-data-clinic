# SPDX-License-Identifier: MIT
"""Tests for MartDeployPipeline._find_job_id job-name resolution.

Regression cover for the step-6 failure where DAB development mode renames a
job to ``[dev <user>] <name>``, so the exact-name lookup on the bare name
missed it and step 6 failed *after* the blessed pre-wipe had emptied the
schema. The resolver now falls back to a dev-mode-aware paginated scan.
"""
from pathlib import Path

from the_data_clinic.platforms.databricks.mart_deploy_pipeline import MartDeployPipeline


def _pipeline() -> MartDeployPipeline:
    return MartDeployPipeline(
        mart_path=Path("data_marts/sepsis"),
        host="https://adb-test.example.com",
        token="dapi_test",
        warehouse_id="wh01",
        dev_catalog="cat_dev",
        source_catalog="cat_src",
        source_marts_catalog="cat_dev",
        target_schema="sepsis",
        job_name="sepsis",
    )


class _FakeResp:
    def __init__(self, ok: bool, payload: dict):
        self.ok = ok
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def _mock_get(mocker, responses: list[dict], ok: bool = True):
    """Patch requests.get to return each payload in turn, then the last again."""
    calls = {"i": 0}

    def _get(url, headers=None, params=None, timeout=None):
        i = min(calls["i"], len(responses) - 1)
        calls["i"] += 1
        return _FakeResp(ok, responses[i])

    return mocker.patch(
        "the_data_clinic.platforms.databricks.mart_deploy_pipeline.requests.get",
        side_effect=_get,
    )


def test_exact_name_match_returned_first(mocker):
    """A prod / non-prefixed job resolves via the exact-name filter."""
    _mock_get(mocker, [{"jobs": [{"job_id": 111, "settings": {"name": "sepsis"}}]}])
    assert _pipeline()._find_job_id() == 111


def test_dev_mode_prefixed_name_resolved(mocker):
    """Exact filter empty; dev-mode '[dev <user>] sepsis' is matched in the scan."""
    get = _mock_get(
        mocker,
        [
            {"jobs": []},  # exact-name filter miss
            {  # unfiltered scan
                "jobs": [
                    {"job_id": 900, "settings": {"name": "ahrq_psi"}},
                    {"job_id": 528, "settings": {"name": "[dev adam_canton] sepsis"}},
                ]
            },
        ],
    )
    assert _pipeline()._find_job_id() == 528
    assert get.call_count == 2


def test_dev_match_preferred_over_loose_suffix(mocker):
    """When both a dev-prefixed and a loose suffix match exist, dev wins."""
    _mock_get(
        mocker,
        [
            {"jobs": []},
            {
                "jobs": [
                    {"job_id": 700, "settings": {"name": "nightly] sepsis"}},
                    {"job_id": 528, "settings": {"name": "[dev adam_canton] sepsis"}},
                ]
            },
        ],
    )
    assert _pipeline()._find_job_id() == 528


def test_no_match_returns_none(mocker):
    """Neither exact nor dev-mode nor suffix match → None (caller fails step)."""
    _mock_get(
        mocker,
        [
            {"jobs": []},
            {"jobs": [{"job_id": 900, "settings": {"name": "ahrq_psi"}}]},
        ],
    )
    assert _pipeline()._find_job_id() is None


def test_pagination_followed_in_scan(mocker):
    """The scan follows has_more/next_page_token to reach a job past page 1."""
    _mock_get(
        mocker,
        [
            {"jobs": []},  # exact miss
            {"jobs": [{"job_id": 1, "settings": {"name": "other"}}],
             "has_more": True, "next_page_token": "pg2"},
            {"jobs": [{"job_id": 528, "settings": {"name": "[dev adam_canton] sepsis"}}]},
        ],
    )
    assert _pipeline()._find_job_id() == 528


def test_non_ok_response_yields_none(mocker):
    """A non-OK jobs/list response resolves to None rather than raising."""
    _mock_get(mocker, [{"jobs": []}], ok=False)
    assert _pipeline()._find_job_id() is None
