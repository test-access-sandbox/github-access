"""The workflows: a job that can reach the App's key runs main's code only, and never for a fork."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
FROM_MAIN = {"pull_request_target", "workflow_run", "push", "schedule", "workflow_dispatch"}


def load(name: str) -> dict[str, Any]:
    d: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text())
    d["on"] = d.pop(True, d.get("on"))  # YAML 1.1 reads the key `on` as true
    return d


def keyed() -> list[tuple[str, str, dict[str, Any]]]:
    """(workflow, job, job) for every job that uses a secret or the environment holding the App's key."""
    out = []
    for f in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in load(f.name)["jobs"].items():
            text = yaml.safe_dump(job)
            if "secrets." in text or "environment" in job:
                out.append((f.name, name, job))
    return out


def test_every_job_with_the_key_is_found() -> None:
    assert {(w, j) for w, j, _ in keyed()} == {
        ("apply.yml", "apply"),
        ("approval.yml", "approval-runner"),
        ("checks.yml", "checks"),
        ("declined.yml", "declined"),
    }


@pytest.mark.parametrize(("workflow", "job_name", "job"), keyed(), ids=[f"{w}:{j}" for w, j, _ in keyed()])
def test_a_job_with_the_key_runs_from_main(workflow: str, job_name: str, job: dict[str, Any]) -> None:
    """Its workflow file and scripts are main's: the environment can allow `main` only."""
    assert set(load(workflow)["on"]) <= FROM_MAIN
    for step in job["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            ref = (step.get("with") or {}).get("ref", "main")
            assert ref in ("main", "${{ github.event.pull_request.base.ref }}"), ref
            assert (step.get("with") or {}).get("persist-credentials") is False
        for line in str(step.get("run", "")).splitlines():
            assert "git checkout" not in line, line  # PR files are read as blobs (pr-files), never checked out


@pytest.mark.parametrize("workflow", ["checks.yml", "approval.yml", "declined.yml"])
def test_pull_requests_from_forks_never_get_the_key(workflow: str) -> None:
    for job in load(workflow)["jobs"].values():
        assert "head.repo.full_name == github.repository" in job["if"]


def test_a_review_starts_no_run_with_the_key() -> None:
    review = load("review.yml")
    assert set(review["on"]) == {"pull_request_review"}
    assert review["permissions"] == {}
    assert "secrets." not in (WORKFLOWS / "review.yml").read_text()
    approval = load("approval.yml")
    assert approval["on"]["workflow_run"]["workflows"] == [review["name"]]
    assert "workflow_run.event == 'pull_request_review'" in approval["jobs"]["approval-runner"]["if"]


def test_the_pull_requests_own_code_runs_without_secrets() -> None:
    tests = load("tests.yml")
    assert set(tests["on"]) == {"pull_request"}
    assert tests["permissions"] == {"contents": "read"}
    assert "secrets." not in (WORKFLOWS / "tests.yml").read_text()
    assert all("environment" not in job for job in tests["jobs"].values())


def test_approval_judges_only_pull_requests_into_main() -> None:
    approval = load("approval.yml")
    assert approval["on"]["pull_request_target"]["branches"] == ["main"]
    assert "pull_requests[0].base.ref == 'main'" in approval["jobs"]["approval-runner"]["if"]


def test_checks_cancel_an_older_run_of_the_same_pull_request() -> None:
    checks = load("checks.yml")
    assert checks["concurrency"] == {
        "group": "checks-${{ github.event.pull_request.number }}",
        "cancel-in-progress": True,
    }
