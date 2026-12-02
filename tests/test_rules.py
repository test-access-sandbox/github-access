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


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            "  ann: ann@example.com",
            "  ann: '[ann@example.com]'",
            "teams/demo.yaml: ann needs a work email under people",
        ),
        ("  ann: ann@example.com", "  ann: a#b@example.com", "teams/demo.yaml: ann needs a work email under people"),
        ("  ann: ann@example.com", "  ann: ann@localhost", "teams/demo.yaml: ann needs a work email under people"),
        (
            "    repositories: [demo-api, demo-web]",
            "    repositories: [demo-api, demo-web, ../x]",
            "teams/demo.yaml: team demo-developers: `../x` is not a repository name",
        ),
        (
            "    repositories: [demo-api, demo-web]",
            "    repositories: [demo-api, demo-web, '..']",
            "teams/demo.yaml: team demo-developers: `..` is not a repository name",
        ),
        (
            "infrastructure: [demo-infra]",
            "infrastructure: [demo-infra, a/b]",
            "teams/demo.yaml: `a/b` is not a repository name",
        ),
        (
            "  demo-developers:\n    parent: demo",
            "  demo-Developers:\n    parent: demo",
            "teams/demo.yaml: team demo-Developers: the name may only use lowercase letters, digits and hyphens",
        ),
        (
            "  - login: bob-ext",
            "  - login: bob/ext",
            "teams/demo.yaml: outside collaborator bob/ext: `bob/ext` is not a GitHub login",
        ),
        (
            "    repository: demo-web",
            "    repository: demo-web?x=1",
            "teams/demo.yaml: outside collaborator dave-ext: `demo-web?x=1` is not a repository name",
        ),
    ],
)
def test_names_that_reach_api_paths(old: str, new: str, message: str) -> None:
    """Hardening: logins, emails, team and repository names are checked before any of them reaches GitHub."""
    errs = errors(demo=edit(DEMO, old, new), pilot=PILOT)
    assert message in errs, errs


def test_ordinary_names_pass() -> None:
    demo = edit(DEMO, "  ann: ann@example.com", "  ann: first.last+tag@mail.amalitech.com")
    demo = edit(demo, "infrastructure: [demo-infra]", "infrastructure: [demo-infra, Demo_Repo.v2]")
    assert errors(demo=demo, pilot=PILOT) == []


LOOP = """\
product: p
people:
  ann: ann@example.com
teams:
  p:
    permission: read
    repositories: [r1]
    members: []
  p-a:
    parent: p-b
    permission: write
    repositories: [r1]
    members: [ann]
  p-b:
    parent: p-a
    permission: read
  p-admins:
    parent: p
    permission: admin
    repositories: [r1]
    members: [ann]
"""


def test_a_parent_loop_is_rejected_and_nothing_hangs() -> None:
    """The reviewer's probe: `p-a` and `p-b` are each other's parent. access_of used to loop for ever."""
    from ghaccess.model import access_of

    files = {"teams/p.yaml": yaml.safe_load(LOOP)}
    errs = check(CFG, files)
    assert "teams/p.yaml: team p-a: `parent:` goes round in a loop (p-a -> p-b -> p-a)" in errs
    assert "teams/p.yaml: team p-b: `parent:` goes round in a loop (p-b -> p-a -> p-b)" in errs
    assert access_of(files, "ann") == {"r1": "admin"}


def test_plan_with_a_parent_loop_finishes() -> None:
    from ghaccess.plan import diff
    from ghaccess.state import OrgState

    diff(CFG, {"teams/p.yaml": yaml.safe_load(LOOP)}, OrgState())


def test_nesting_depth() -> None:
    def nested(levels: int) -> dict[str, Any]:
        teams: dict[str, Any] = {
            "p": {"permission": "read"},
            "p-admins": {"parent": "p", "permission": "admin", "members": ["ann"]},
        }
        parent = "p"
        for i in range(levels):
            teams[f"p-{i}"] = {"parent": parent, "permission": "read"}
            parent = f"p-{i}"
        return {"teams/p.yaml": {"product": "p", "people": {"ann": "a@example.com"}, "teams": teams}}

    assert not [e for e in check(CFG, nested(3)) if "deep" in e]
    assert "teams/p.yaml: team p-3: nested too deep: at most 3 levels below `p`" in check(CFG, nested(4))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            "    repositories: [demo-api, demo-web]",
            "    repositories: [demo-api, demo-web, github-access]",
            "teams/demo.yaml: team demo-developers: `github-access` is kept for the access machinery: no product may list it",
        ),
        (
            "    repositories: [demo-api, demo-web]",
            "    repositories: [demo-api, demo-web, Access-Requests]",
            "teams/demo.yaml: team demo-developers: `Access-Requests` is kept for the access machinery: no product may list it",
        ),
        (
            "    repositories: [demo-api, demo-web]",
            "    repositories: [demo-api, demo-web, .github]",
            "teams/demo.yaml: team demo-developers: `.github` is kept for the access machinery: no product may list it",
        ),
        (
            "infrastructure: [demo-infra]",
            "infrastructure: [demo-infra, github-access]",
            "teams/demo.yaml: `github-access` is kept for the access machinery: no product may list it",
        ),
        (
            "    repository: demo-api\n",
            "    repository: .github\n",
            "teams/demo.yaml: outside collaborator bob-ext: `.github` is kept for the access machinery: no product may list it",
        ),
        (
            "    permission: admin\n",
            "    permission: maintain\n",
            "teams/demo.yaml: team demo-admins: permission must be admin",
        ),
        (
            "    permission: admin\n    repositories: [demo-api, demo-infra, demo-web]",
            "    permission: admin\n    repositories: [demo-api]",
            "teams/demo.yaml: team demo-admins: needs every repository of the product (missing: demo-infra, demo-web)",
        ),
    ],
)
def test_machinery_and_admin_rules(old: str, new: str, message: str) -> None:
    assert message in errors(demo=edit(DEMO, old, new))


@pytest.mark.parametrize("name", ["iam", "legacy-keep", "github-access", "access-requests"])
def test_machinery_team_names_are_kept(name: str) -> None:
    """A product called like the backup team, a kept team or the machinery's repositories."""
    text = PILOT.replace("pilot", name)
    assert f"teams/{name}.yaml: team {name}: this name is kept for the access machinery (config.yaml)" in check(
        CFG, {f"teams/{name}.yaml": yaml.safe_load(text)}
    )
