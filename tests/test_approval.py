"""The `approval` command: who may approve, the comment, the review requests and the commit status."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fake_github import FakeGitHub, Pull
from helpers import (
    APP,
    BOT_COMMITS,
    BOTH,
    DEMO,
    DEMO_NO_OUTSIDE,
    PILOT,
    Result,
    app_pull,
    bot_body,
    drift_org,
    edit,
    git,
    join,
    make_repo,
    run,
)

NOC = {**BOTH, "teams/demo.yaml": DEMO_NO_OUTSIDE}
KOFI = join(DEMO_NO_OUTSIDE, "    members: [cat, ghost]", "kofi")
EVE_DEV = join(DEMO_NO_OUTSIDE, "    members: [cat, ghost]", "eve")
CAT_MAINT = edit(DEMO_NO_OUTSIDE, "    members: [dan]", "    members: [dan, cat]")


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
    status: bool = True,
    base: dict[str, str] = NOC,
) -> tuple[Result, FakeGitHub]:
    """Judge `pull` at its head commit (the `head` files, committed on top of `base`), as approval.yml does."""
    g = matched_org(tmp_path, monkeypatch)
    head = {**head, **{f: "changed\n" for f in pull.files if not f.startswith("teams/")}}
    root = make_repo(tmp_path / "repo", base, head, commit_head=True)
    sha = git(root, "rev-parse", "HEAD")
    pull.head_sha = sha
    for rv in pull.reviews:
        rv.setdefault("commit_id", sha)
    g.add_pull("github-access", pull)
    argv = ["approval", str(pull.number), "HEAD~1", sha] + (["--status"] if status else [])
    return run("cli", argv, root, g, monkeypatch), g


def bot_pull(n: int, who: str, **kw: Any) -> Pull:
    kw.setdefault("files", ["teams/demo.yaml"])
    return app_pull(n, who, **kw)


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
    assert r.code == 0, r
    assert r.out == WAITING_KOFI
    assert r.summary == WAITING_KOFI
    assert g.comments[("github-access", 11)][0]["body"] == "<!-- access-approval -->\n" + WAITING_KOFI.rstrip()
    assert g.pulls[("github-access", 11)].requested == ["ann", "bob"]
    assert g.statuses == [
        {
            "context": "independent-approval",
            "description": "Waiting for an approval that counts (see comment)",
            "sha": g.pulls[("github-access", 11)].head_sha,
            "state": "failure",
            "target_url": "https://github.com/test-org/github-access/actions/runs/123",
        }
    ]


def test_status_is_posted_with_the_app_token(tmp_path: Path, monkeypatch: Any) -> None:
    """Branch protection requires the status from the access App, so a workflow's GITHUB_TOKEN can't fake it."""
    _, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": KOFI}, bot_pull(11, "kofi"))
    assert {c.token for c in g.calls} == {"app-token"}
    assert len(g.statuses) == 1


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
    assert "- Pushed by: unknown, not only the bot (the commits name @cat): a reviewer must approve" in r.out


def test_no_reason_and_no_status(tmp_path: Path, monkeypatch: Any) -> None:
    pull = Pull(
        14,
        "cat",
        "User",
        "please",
        files=["teams/demo.yaml"],
        commits=[{"author": {"login": "cat", "type": "User"}, "committer": None}],
    )
    g = matched_org(tmp_path, monkeypatch)
    g.comments[("github-access", 14)] = [
        {"id": 5, "body": "<!-- access-approval -->\nold", "user": {"login": "b", "type": "Bot"}}
    ]
    root = make_repo(tmp_path / "repo", NOC, {**NOC, "teams/demo.yaml": CAT_MAINT}, commit_head=True)
    pull.head_sha = git(root, "rev-parse", "HEAD")
    g.add_pull("github-access", pull)
    r = run("cli", ["approval", "14", "HEAD~1", pull.head_sha], root, g, monkeypatch)
    assert r.code == 1
    assert r.out.endswith("\nAdd a line `Reason: <why>` to the pull request description.\n")
    assert r.writes[0].startswith("PATCH /repos/test-org/github-access/issues/comments/5 ")
    assert g.statuses == []


def test_new_product_goes_to_the_backup_team(tmp_path: Path, monkeypatch: Any) -> None:
    newp = PILOT.replace("pilot", "newp")
    pull = app_pull(15, "eve", files=["teams/newp.yaml"], requested=["owner1"])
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


# ------------------------------------------------------------ the commit judged


def test_an_approval_of_an_earlier_push_does_not_count(tmp_path: Path, monkeypatch: Any) -> None:
    reviews = [{"user": {"login": "ann"}, "state": "APPROVED", "commit_id": "0" * 40}]
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": KOFI}, bot_pull(11, "kofi", reviews=reviews))
    assert r.out == WAITING_KOFI
    assert g.statuses[0]["state"] == "failure"


def test_a_pull_request_that_moved_on_is_not_judged(tmp_path: Path, monkeypatch: Any) -> None:
    """The event's head SHA is not the pull request's head any more: nothing is posted, the newer run decides."""
    g = matched_org(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", NOC, {**NOC, "teams/demo.yaml": KOFI}, commit_head=True)
    old = git(root, "rev-parse", "HEAD")
    g.add_pull("github-access", bot_pull(11, "kofi", head_sha="f" * 40))
    r = run("cli", ["approval", "11", "HEAD~1", old, "--status"], root, g, monkeypatch)
    assert r.code == 1
    assert r.out.startswith(f"Pull request #11 has moved on from {old} to {'f' * 40}")
    assert r.writes == []
    assert g.statuses == []


def test_the_files_are_read_at_the_commit_judged(tmp_path: Path, monkeypatch: Any) -> None:
    """Whatever the working tree holds, approval reads teams/ at HEAD_SHA."""
    g = matched_org(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", NOC, {**NOC, "teams/demo.yaml": KOFI}, commit_head=True)
    sha = git(root, "rev-parse", "HEAD")
    (root / "teams" / "demo.yaml").write_text(EVE_DEV)  # not committed: must not be judged
    g.add_pull("github-access", bot_pull(11, "kofi", head_sha=sha))
    r = run("cli", ["approval", "11", "HEAD~1", sha, "--status"], root, g, monkeypatch)
    assert r.out == WAITING_KOFI
    assert g.statuses[0]["sha"] == sha


# ------------------------------------------------------------ who asked: never from editable text


def test_the_description_does_not_say_who_asked(tmp_path: Path, monkeypatch: Any) -> None:
    """The App's pull request says "Requested by @ann" (an admin), but eve opened the request: eve asked."""
    pull = bot_pull(12, "eve")
    pull.body = bot_body("ann")
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert "- Asked by @eve" in r.out
    assert "approved automatically" not in r.out
    assert g.statuses[0]["state"] == "failure"


def test_another_bot_is_not_the_app(tmp_path: Path, monkeypatch: Any) -> None:
    pull = Pull(
        12, "evil[bot]", "Bot", bot_body("ann"), files=["teams/demo.yaml"], head_ref="request-5", request_author="ann"
    )
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert "- Asked by @evil[bot]" in r.out
    assert g.statuses[0]["state"] == "failure"


def test_a_fork_branch_named_like_a_request_is_not_one(tmp_path: Path, monkeypatch: Any) -> None:
    pull = bot_pull(12, "ann", head_repo="someone/github-access")
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert "approved automatically" not in r.out
    assert g.statuses[0]["state"] == "failure"


@pytest.mark.parametrize(
    "commit",
    [
        {"author": {"login": "ann", "type": "User"}, "committer": {"login": "ann", "type": "User"}},
        # A person's commit with the App's name and email: GitHub links it to the App, but cannot verify it.
        {
            "author": {"login": APP, "type": "Bot"},
            "committer": {"login": APP, "type": "Bot"},
            "commit": {"verification": {"verified": False, "reason": "unsigned"}},
        },
        {"author": None, "committer": None, "commit": {"verification": {"verified": False}}},
    ],
    ids=["a person", "forged App author", "no account"],
)
def test_a_commit_the_app_did_not_make_makes_it_a_persons_pull_request(
    tmp_path: Path, monkeypatch: Any, commit: dict[str, Any]
) -> None:
    """ann's request would be automatic; with someone else's commit on the branch it needs a reviewer."""
    pull = bot_pull(12, "ann", commits=[*BOT_COMMITS, commit])
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert "approved automatically" not in r.out
    assert "- Pushed by: the bot only" not in r.out
    assert g.statuses[0]["state"] == "failure"


def test_a_pushed_commit_naming_an_admin_still_needs_someone_else(tmp_path: Path, monkeypatch: Any) -> None:
    """Anyone with Write pushes a commit whose author line says bob (an admin). Who pushed is unknown: nothing
    is automatic, ann (who asked) and eve (who gains) never count, and bob, named as a pusher, doesn't either."""
    forged = {"author": {"login": "bob", "type": "User"}, "committer": {"login": "bob", "type": "User"}}
    reviews = [{"user": {"login": u}, "state": "APPROVED"} for u in ("ann", "bob", "eve")]
    pull = bot_pull(12, "ann", commits=[*BOT_COMMITS, forged], reviews=reviews)
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert "approved automatically" not in r.out
    assert "Not counted: @ann, @bob, @eve" in r.out
    assert "| `teams/demo.yaml` | backup team: @godc, @owner1 | waiting |" in r.out
    assert g.statuses[0]["state"] == "failure"


def test_a_renamed_branch_is_not_the_request_it_names(tmp_path: Path, monkeypatch: Any) -> None:
    """The App's pull request for request 5 has its branch renamed to request-6, which ann opened: without the
    App's comment on issue 6 naming the pull request, it is nobody's request and has no reason."""
    pull = bot_pull(12, "ann", request=6, linked=False)
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert "- Asked by @ann" not in r.out
    assert "approved automatically" not in r.out
    assert g.statuses[0]["state"] == "failure"


def test_only_the_apps_comment_naming_this_pull_request_confirms_it(monkeypatch: Any) -> None:
    from ghaccess.github import GitHubClient
    from ghaccess.origin import confirmed

    monkeypatch.setenv("APP_SLUG", "access-bot")
    g = FakeGitHub("test-org")
    pr = g.add_pull("github-access", bot_pull(12, "ann", linked=False)).json("github-access", "test-org")
    cfg = {"org": "test-org", "request_repo": "access-requests"}
    gh = GitHubClient("t", transport=g)
    other = "https://github.com/test-org/github-access/pull/1"
    g.comments[("access-requests", 5)] = [{"user": {"login": APP}, "body": f"Pull request opened: {other}2x"}]
    assert not confirmed(gh, cfg, 5, pr)  # pull/12x is not pull/12
    g.comments[("access-requests", 5)][0]["body"] = f"Pull request opened: {pr['html_url']}\n"
    assert confirmed(gh, cfg, 5, pr)
    g.comments[("access-requests", 5)][0]["user"] = {"login": "ann"}  # a person can paste the link: not the App
    assert not confirmed(gh, cfg, 5, pr)


def test_the_apps_own_request_is_automatic(tmp_path: Path, monkeypatch: Any) -> None:
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, bot_pull(12, "ann"))
    assert "nobody needed: admin @ann adds @eve" in r.out
    assert g.statuses[0]["state"] == "success"


def test_a_persons_requested_by_line_is_ignored(tmp_path: Path, monkeypatch: Any) -> None:
    pull = Pull(
        13,
        "cat",
        "User",
        bot_body("ann"),
        files=["teams/demo.yaml"],
        commits=[{"author": {"login": "cat", "type": "User"}, "committer": {"login": "web-flow"}}],
    )
    r, _ = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert "- Asked by @cat" in r.out
    assert "approved automatically" not in r.out


# ------------------------------------------------------------ what the product is: the backup team decides


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        (
            "    repositories: [demo-api, demo-infra, demo-web]\n    members: [ann, bob]",
            "    repositories: [demo-api, demo-infra, demo-web, demo-new]\n    members: [ann, bob]",
            "new repository `demo-new`",
        ),
        (
            "  demo-admins:\n",
            "  demo-qa:\n    parent: demo\n    permission: read\n    members: []\n  demo-admins:\n",
            "new team `demo-qa`",
        ),
    ],
    ids=["repository", "team"],
)
def test_changes_to_what_the_product_is_need_the_backup_team(
    tmp_path: Path, monkeypatch: Any, old: str, new: str, why: str
) -> None:
    pull = Pull(
        17,
        "cat",
        "User",
        "Reason: x",
        files=["teams/demo.yaml"],
        commits=[{"author": {"login": "cat", "type": "User"}, "committer": {"login": "web-flow"}}],
        reviews=[{"user": {"login": "ann"}, "state": "APPROVED"}],
    )
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": edit(DEMO_NO_OUTSIDE, old, new)}, pull)
    assert f"| `teams/demo.yaml` | backup team ({why}): @godc, @owner1 | waiting |" in r.out, r.out
    assert g.statuses[0]["state"] == "failure"  # an admin's approval is not enough


def test_a_pull_request_into_another_branch_posts_nothing(tmp_path: Path, monkeypatch: Any) -> None:
    """X into Y has the same head commit as X into main: a status for it would count for both."""
    pull = bot_pull(12, "ann", base_ref="side")
    r, g = approve(tmp_path, monkeypatch, {**NOC, "teams/demo.yaml": EVE_DEV}, pull)
    assert r.code == 1
    assert "is not into `main`" in r.out
    assert g.statuses == []


def test_the_changed_paths_come_from_git_not_the_files_api(tmp_path: Path, monkeypatch: Any) -> None:
    """The pull request's files list says demo only; the commit also changes README.md: the backup team decides."""
    pull = bot_pull(12, "ann", files=["teams/demo.yaml"])
    g = matched_org(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", NOC, {**NOC, "teams/demo.yaml": EVE_DEV, "README.md": "x\n"}, commit_head=True)
    sha = git(root, "rev-parse", "HEAD")
    pull.head_sha = sha
    g.add_pull("github-access", pull)
    r = run("cli", ["approval", "12", "HEAD~1", sha, "--status"], root, g, monkeypatch)
    assert "| `README.md` | backup team:" in r.out
    assert "approved automatically" not in r.out
    assert g.statuses[0]["state"] == "failure"
