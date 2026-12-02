"""The rules in `check`: the messages people see when a product file is wrong."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from ghaccess.rules import check

from helpers import BAD, BOTH, CONFIG, DEMO, PILOT, edit, make_repo, run

GOLDEN = Path(__file__).parent / "golden"
CFG = yaml.safe_load(CONFIG)


def errors(**files: str) -> list[str]:
    return check(CFG, {f"teams/{k}.yaml": yaml.safe_load(v) or {} for k, v in files.items()})


def test_good_files_pass() -> None:
    assert errors(demo=DEMO, pilot=PILOT) == []


def test_broken_files_golden(tmp_path: Path, monkeypatch: Any) -> None:
    """Every message, in order, as the original access.py printed them."""
    from fake_github import FakeGitHub

    root = make_repo(tmp_path, {**BOTH, "teams/bad.yaml": BAD, "teams/misnamed.yaml": "product: other\n"})
    r = run("cli", ["check"], root, FakeGitHub(), monkeypatch)
    assert r.code == 1
    assert r.out == (GOLDEN / "check_broken.txt").read_text()
    assert r.summary.startswith("### Checks failed\n\n- teams/bad.yaml: `-bad-` is not a GitHub login\n")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("  ann: ann@example.com", "  ann: not-an-email", "teams/demo.yaml: ann needs a work email under people"),
        ("  ann: ann@example.com", "  ann:", "teams/demo.yaml: ann needs a work email under people"),
        ("  ann: ann@example.com", "  ann_x: a@example.com", "teams/demo.yaml: `ann_x` is not a GitHub login"),
        (
            "    members: [ann, bob]",
            "    members: [ann, bob, cat]",
            "teams/demo.yaml: team demo-admins: 3 people, at most 2",
        ),
        ("    members: [ann, bob]", "    members: []", "teams/demo.yaml: needs `demo-admins` with at least one person"),
        (
            "    members: [dan]",
            "    members: [dan, ann, bob, cat]",
            "teams/demo.yaml: team demo-maintainers: 4 people, at most 3",
        ),
        ("mode: enforce", "mode: strict", "teams/demo.yaml: `mode:` must be one of additive, enforce"),
        (
            "    permission: write\n    repositories: [demo-api, demo-web]",
            "    permission: write\n    repositories: [demo-api, demo-web, demo-infra]",
            "teams/demo.yaml: team demo-developers: developers only read infrastructure (demo-infra)",
        ),
        (
            "  demo-developers:\n    parent: demo\n    permission: write",
            "  demo-developers:\n    parent: demo\n    permission: admin",
            "teams/demo.yaml: team demo-developers: only an -admins team may have admin",
        ),
        (
            "  demo-developers:\n    parent: demo\n    permission: write",
            "  demo-developers:\n    parent: demo\n    permission: maintain",
            "teams/demo.yaml: team demo-developers: only a -maintainers team may have maintain",
        ),
        (
            "    permission: read\n    sponsor: ann",
            "    permission: admin\n    sponsor: ann",
            "teams/demo.yaml: outside collaborator dave-ext: write at most",
        ),
    ],
)
def test_one_rule(old: str, new: str, message: str) -> None:
    errs = errors(demo=edit(DEMO, old, new), pilot=PILOT)
    assert any(e.startswith(message) for e in errs), errs


def test_maintain_and_admin_may_write_infrastructure() -> None:
    assert errors(demo=DEMO) == []  # demo-maintainers and demo-admins both list demo-infra


def test_team_in_two_files() -> None:
    other = PILOT.replace("pilot", "other").replace(
        "  other-admins:", "  demo-admins:\n    parent: other\n    permission: read\n  other-admins:"
    )
    assert "teams/other.yaml: team demo-admins: also declared in teams/demo.yaml" in errors(demo=DEMO, other=other)


def test_expiry_uses_today() -> None:
    files = {"teams/demo.yaml": yaml.safe_load(DEMO)}
    assert check(CFG, files, today=datetime.date(2098, 12, 31)) == []
    assert check(CFG, files, today=datetime.date(2099, 1, 2)) == [
        "teams/demo.yaml: outside collaborator bob-ext: expired on 2099-01-01; renew it or remove the entry",
        "teams/demo.yaml: outside collaborator dave-ext: expired on 2099-01-01; renew it or remove the entry",
    ]


def test_additive_is_the_default_mode() -> None:
    assert "mode" not in yaml.safe_load(PILOT)
    assert errors(pilot=PILOT) == []
