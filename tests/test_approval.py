"""The `approval` command: who may approve, the comment, the review requests and the commit status."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fake_github import FakeGitHub, Pull
from helpers import (
    BOT_COMMITS,
    BOTH,
    DEMO,
    DEMO_NO_OUTSIDE,
    PILOT,
    Result,
    bot_body,
    drift_org,
    edit,
    join,
    make_repo,
    run,
)

NOC = {**BOTH, "teams/demo.yaml": DEMO_NO_OUTSIDE}
KOFI = join(DEMO_NO_OUTSIDE, "    members: [cat, ghost]", "kofi")
EVE_DEV = join(DEMO_NO_OUTSIDE, "    members: [cat, ghost]", "eve")
CAT_MAINT = edit(DEMO_NO_OUTSIDE, "    members: [dan]", "    members: [dan, cat]")
STATUS = {"STATUS_TOKEN": "status-token"}


def matched_org(tmp_path: Path, monkeypatch: Any) -> FakeGitHub:
    """The drift org after one apply: nothing left for apply to change."""
    g = drift_org()
    run("cli", ["apply"], make_repo(tmp_path / "applied", BOTH), g, monkeypatch)
    g.calls.clear()
    return g


def approve(
    tmp_path: Path,
    monkeypatch: Any,
    head: dict[str, str],
    pull: Pull,
    env: dict[str, str] | None = None,
    base: dict[str, str] = NOC,
) -> tuple[Result, FakeGitHub]:
    g = matched_org(tmp_path, monkeypatch)
    g.add_pull("github-access", pull)
    root = make_repo(tmp_path / "repo", base, head)
    return run(
        "cli", ["approval", str(pull.number), "HEAD"], root, g, monkeypatch, env=env if env is not None else STATUS
    ), g


def bot_pull(n: int, who: str, **kw: Any) -> Pull:
    return Pull(n, "access-bot[bot]", "Bot", bot_body(who), files=["teams/demo.yaml"], commits=BOT_COMMITS, **kw)


WAITING_KOFI = """\
### Independent approval: waiting

- Asked by @kofi
- Access goes up for: @kofi
- Pushed by: the bot only

| Changed | Who may approve | Approved by |
| --- | --- | --- |
| `teams/demo.yaml` | admins: @ann, @bob | waiting |
"""


def test_waiting_for_an_admin(tmp_path: Path, monkeypatch: Any) -> None:
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": KOFI}, bot_pull(11, "kofi"))
    assert r.code == 0
    assert r.out == WAITING_KOFI
    assert r.summary == WAITING_KOFI
    assert g.comments[("github-access", 11)][0]["body"] == "<!-- access-approval -->\n" + WAITING_KOFI.rstrip()
    assert g.pulls[("github-access", 11)].requested == ["ann", "bob"]
    assert g.statuses == [
        {
            "context": "independent-approval",
            "description": "Waiting for an approval that counts (see comment)",
            "sha": "headsha",
            "state": "failure",
            "target_url": "https://github.com/test-org/github-access/actions/runs/123",
        }
    ]


def test_status_is_posted_with_the_status_token_only(tmp_path: Path, monkeypatch: Any) -> None:
    _, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": KOFI}, bot_pull(11, "kofi"))
    assert [c.token for c in g.calls if "/statuses/" in c.path] == ["status-token"]
    assert {c.token for c in g.calls if "/statuses/" not in c.path} == {"app-token"}


def test_admin_approval_passes(tmp_path: Path, monkeypatch: Any) -> None:
    reviews = [
        {"user": {"login": "bob"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "ann"}, "state": "APPROVED"},
    ]
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": KOFI}, bot_pull(11, "kofi", reviews=reviews))
    assert r.out.startswith("### Independent approval: passed")
    assert "| `teams/demo.yaml` | admins: @ann, @bob | @ann |" in r.out
    assert g.statuses[0]["state"] == "success"
    assert g.statuses[0]["description"] == "Approved by someone allowed to approve"
    assert g.pulls[("github-access", 11)].requested == []


def test_self_approval_is_not_counted(tmp_path: Path, monkeypatch: Any) -> None:
    reviews = [
        {"user": {"login": "kofi"}, "state": "APPROVED"},
        {"user": {"login": "bob"}, "state": "COMMENTED"},
        {"user": {"login": "ann"}, "state": "APPROVED"},
        {"user": {"login": "ann"}, "state": "DISMISSED"},
    ]
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": KOFI}, bot_pull(11, "kofi", reviews=reviews))
    assert r.out == WAITING_KOFI + (
        "\nNot counted: @kofi asked for, pushed to, or gains access from this change, so cannot approve it.\n"
    )
    assert g.statuses[0]["state"] == "failure"


def test_admin_who_gains_access_cannot_approve_it(tmp_path: Path, monkeypatch: Any) -> None:
    head = join(DEMO_NO_OUTSIDE, "    members: [cat, ghost]", "kofi")
    head = edit(head, "    members: [dan]", "    members: [dan, bob]")
    reviews = [{"user": {"login": "bob"}, "state": "APPROVED"}]
    r, _ = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": head}, bot_pull(11, "kofi", reviews=reviews))
    assert "- Access goes up for: @kofi" in r.out  # bob is an admin already: Maintain is not more than Admin
    assert "| `teams/demo.yaml` | admins: @ann, @bob | @bob |" in r.out


def test_automatic_approval(tmp_path: Path, monkeypatch: Any) -> None:
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, bot_pull(12, "ann"))
    assert r.out == (
        "### Independent approval: passed\n\n- Asked by @ann\n- Access goes up for: @eve\n- Pushed by: the bot only\n\n"
        "| Changed | Who may approve | Approved by |\n| --- | --- | --- |\n"
        "| `teams/demo.yaml` | nobody needed: admin @ann adds @eve at developer level or lower | approved automatically |\n"
    )
    assert g.statuses[0]["state"] == "success"


def test_other_files_need_the_backup_team(tmp_path: Path, monkeypatch: Any) -> None:
    pull = Pull(
        13,
        "cat",
        "User",
        "Reason: I lead now",
        files=["README.md", "teams/demo.yaml"],
        commits=[{"author": {"login": "cat", "type": "User"}, "committer": {"login": "web-flow"}}],
        reviews=[{"user": {"login": "godc"}, "state": "APPROVED"}],
    )
    r, _ = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": CAT_MAINT}, pull)
    assert (
        "| `teams/demo.yaml` | admins: @ann, @bob | waiting |\n| `README.md` | backup team: @godc, @owner1 | @godc |"
        in r.out
    )
    assert "- Pushed by: @cat" in r.out


def test_no_reason_and_no_status_token(tmp_path: Path, monkeypatch: Any) -> None:
    pull = Pull(
        14,
        "cat",
        "User",
        "please",
        files=["teams/demo.yaml"],
        commits=[{"author": {"login": "cat", "type": "User"}, "committer": None}],
    )
    g = matched_org(tmp_path, monkeypatch)
    g.add_pull("github-access", pull)
    g.comments[("github-access", 14)] = [
        {"id": 5, "body": "<!-- access-approval -->\nold", "user": {"login": "b", "type": "Bot"}}
    ]
    root = make_repo(tmp_path / "repo", NOC, {**NOC, "teams/demo.yaml": CAT_MAINT})
    r = run("cli", ["approval", "14", "HEAD"], root, g, monkeypatch, env={"STATUS_TOKEN": ""})
    assert r.code == 1
    assert r.out.endswith("\nAdd a line `Reason: <why>` to the pull request description.\n")
    assert r.writes[0].startswith("PATCH /repos/test-org/github-access/issues/comments/5 ")
    assert g.statuses == []


def test_new_product_goes_to_the_backup_team(tmp_path: Path, monkeypatch: Any) -> None:
    newp = PILOT.replace("pilot", "newp")
    pull = Pull(
        15,
        "access-bot[bot]",
        "Bot",
        bot_body("eve"),
        files=["teams/newp.yaml"],
        commits=BOT_COMMITS,
        requested=["owner1"],
    )
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/newp.yaml": newp}, pull)
    assert "| `teams/newp.yaml` | backup team: @godc, @owner1 | waiting |" in r.out
    assert "- Access goes up for: @ann, @eve" in r.out
    assert g.pulls[("github-access", 15)].requested == ["owner1"]  # one of them is asked already
    assert not any("requested_reviewers" in w for w in r.writes)


def test_removed_product_with_admin_as_author(tmp_path: Path, monkeypatch: Any) -> None:
    pull = Pull(
        16,
        "ann",
        "User",
        "Reason: gone",
        files=["teams/pilot.yaml"],
        commits=[{"author": {"login": "ann", "type": "User"}, "committer": {"login": "ann", "type": "User"}}],
    )
    r, g = approve(tmp_path, monkeypatch, {"teams/demo.yaml": DEMO_NO_OUTSIDE}, pull)
    assert "| `teams/pilot.yaml` | backup team: @godc, @owner1 | waiting |" in r.out
    assert g.pulls[("github-access", 16)].requested == ["godc", "owner1"]


def test_product_with_outside_collaborators(tmp_path: Path, monkeypatch: Any) -> None:
    """The original crashed here: `expires:` dates could not be compared."""
    head = join(DEMO, "    members: [cat, ghost]", "kofi")
    r, _ = approve(tmp_path, monkeypatch, {**BOTH, "teams/demo.yaml": head}, bot_pull(11, "kofi"), base=BOTH)
    assert r.code == 0
    assert r.out == WAITING_KOFI


def test_status_goes_on_the_commit_that_was_judged(tmp_path: Path, monkeypatch: Any) -> None:
    """One read of the pull request: the status is posted on the head commit seen at the start."""
    _, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": KOFI}, bot_pull(11, "kofi"))
    assert sum(1 for c in g.calls if c.method == "GET" and c.path == "/repos/test-org/github-access/pulls/11") == 1


@pytest.mark.parametrize(
    "argv", [["approval", "x", "HEAD"], ["approval", "1", "--upload-pack=evil"], ["approval", "1"]]
)
def test_arguments_are_checked(tmp_path: Path, monkeypatch: Any, argv: list[str]) -> None:
    r = run("cli", argv, make_repo(tmp_path, NOC), FakeGitHub(), monkeypatch)
    assert r.code == 2
    assert r.writes == []
