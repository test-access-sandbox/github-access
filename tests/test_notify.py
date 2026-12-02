"""Telling requesters: `apply --notify SHA` after a merge, and `declined N`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from fake_github import FakeGitHub, Pull
from helpers import APP, BOTH, DEMO, PILOT, app_pull, bot_body, drift_org, edit, git, join, make_repo, run

KOFI = join(DEMO, "    members: [cat, ghost]", "kofi")
URL = "https://github.com/test-org/github-access/pull/21"


def said(g: FakeGitHub, n: int | None = None) -> list[str]:
    """What the scripts said on request issues (on issue `n` only, if given): not the App's comment that links a
    request to its pull request, and without the hidden marker on each notice."""
    return [
        re.sub(r"^<!-- access-notify \d+ \w+ -->\n", "", c["body"])
        for (repo, k), cs in sorted(g.comments.items())
        if repo == "access-requests" and n in (None, k)
        for c in cs
        if not c["body"].startswith("Pull request opened: ")
    ]


def told(g: FakeGitHub) -> list[int]:
    """The request issues the scripts said something on."""
    return sorted({k for (repo, k) in g.comments if repo == "access-requests" and said(g, k)})


def changed(issues: dict[Any, Any]) -> dict[Any, Any]:
    """What the scripts changed on request issues: labels beyond `access-request`, state, state_reason."""
    out = {}
    for k, v in issues.items():
        got = {f: v[f] for f in ("labels", "state", "state_reason") if f in v}
        if got.get("labels") == ["access-request"]:
            del got["labels"]
        if got.get("state") == "open":
            del got["state"]
        if got:
            out[k] = got
    return out


def notify(
    tmp_path: Path,
    monkeypatch: Any,
    head: dict[str, str],
    body: str,
    fail: tuple[str, str] | None = None,
    single: bool = False,
) -> tuple[int | str, list[str], dict[Any, Any]]:
    """Merge pull request 21 (made from `body`) as the HEAD commit, then `apply --notify`."""
    g = drift_org()
    run("cli", ["apply"], make_repo(tmp_path / "applied", BOTH), g, monkeypatch)
    if fail:
        g.fail[fail] = [422]
    root = (
        make_repo(tmp_path / "repo", head, commit_head=False)
        if single
        else make_repo(tmp_path / "repo", BOTH, head, commit_head=True)
    )
    sha = git(root, "rev-parse", "HEAD")
    m = re.search(r"Requested by @(\S+?):.*Request: test-org/access-requests#(\d+)", body, re.S)
    merged: dict[str, Any] = {"merged_at": "2026-01-01T00:00:00Z", "merge_sha": sha, "state": "closed"}
    pull = app_pull(21, m.group(1), int(m.group(2)), **merged) if m else Pull(21, APP, "Bot", body, **merged)
    g.add_pull("github-access", pull)
    r = run("cli", ["apply", "--notify"], root, g, monkeypatch)
    return r.code, said(g), changed(g.issues)


def test_one_person_joins(tmp_path: Path, monkeypatch: Any) -> None:
    code, comments, issues = notify(tmp_path, monkeypatch, {**BOTH, "teams/demo.yaml": KOFI}, bot_body("kofi", 31))
    assert code == 0
    assert comments == [
        "Done. @kofi's access now, through their teams:\n\n| Repository | Access |\n| --- | --- |\n"
        f"| `demo-api` | Write |\n| `demo-infra` | Read |\n| `demo-web` | Write |\n\nApproved in {URL}."
    ]
    assert issues == {
        ("access-requests", 31): {"labels": ["access-request", "done"], "state": "closed", "state_reason": "completed"}
    }


def test_leaving_an_additive_product(tmp_path: Path, monkeypatch: Any) -> None:
    head = edit(edit(PILOT, "    members: [eve]", "    members: []"), "  eve: eve@example.com\n", "")
    _, comments, _ = notify(tmp_path, monkeypatch, {**BOTH, "teams/pilot.yaml": head}, bot_body("eve", 32))
    assert comments == [
        "Done. @eve is removed in the file, but keeps their current GitHub access until `pilot` moves to enforce "
        f"(additive mode). Approved in {URL}."
    ]


def test_bulk_change(tmp_path: Path, monkeypatch: Any) -> None:
    """kofi gains Read on `pilot-missing`, which does not exist: not "Done", but what is missing."""
    head = edit(
        edit(PILOT, "    members: [eve]", "    members: [kofi]"),
        "  eve: eve@example.com\n",
        "  kofi: kofi@example.com\n",
    )
    _, comments, issues = notify(tmp_path, monkeypatch, {**BOTH, "teams/pilot.yaml": head}, bot_body("ann", 33))
    assert comments == [
        f"Approved in {URL}, but not all of it could be applied yet:\n\n"
        "- Repository `pilot-missing` does not exist in test-org.\n\n"
        "This request stays open: I'll comment here when it is done."
    ]
    assert issues == {("access-requests", 33): {"labels": ["access-request", "apply-incomplete"]}}


def test_someone_not_in_the_org_is_not_done(tmp_path: Path, monkeypatch: Any) -> None:
    head = join(DEMO, "    members: [cat, ghost]", "newbie")
    _, comments, issues = notify(tmp_path, monkeypatch, {**BOTH, "teams/demo.yaml": head}, bot_body("newbie", 37))
    assert comments == [
        f"Approved in {URL}, but not all of it could be applied yet:\n\n"
        "- @newbie is not a member of test-org, so is not added to `demo-developers`. Invite them to the org first."
        "\n\nThis request stays open: I'll comment here when it is done."
    ]
    assert issues == {("access-requests", 37): {"labels": ["access-request", "apply-incomplete"]}}


def test_a_note_about_someone_else_does_not_hold_a_request(tmp_path: Path, monkeypatch: Any) -> None:
    """ghost, already in demo's file, is not in the org: kofi's request is still done."""
    _, comments, _ = notify(tmp_path, monkeypatch, {**BOTH, "teams/demo.yaml": KOFI}, bot_body("kofi", 31))
    assert comments[0].startswith("Done. @kofi's access now")


def test_bulk_change_enforce(tmp_path: Path, monkeypatch: Any) -> None:
    head = edit(KOFI, "members: [cat, ghost, kofi]", "members: [ghost, kofi]")
    _, comments, _ = notify(tmp_path, monkeypatch, {**BOTH, "teams/demo.yaml": head}, bot_body("ann", 36))
    assert comments == [
        "Done. Access now, through their teams:\n\n- @cat: no access through any product team\n"
        f"- @kofi: Write on `demo-api`, `demo-web`; Read on `demo-infra`\n\nApproved in {URL}."
    ]


def test_apply_failed(tmp_path: Path, monkeypatch: Any) -> None:
    code, comments, issues = notify(
        tmp_path,
        monkeypatch,
        {**BOTH, "teams/demo.yaml": KOFI},
        bot_body("kofi", 34),
        fail=("PUT", "/orgs/test-org/teams/demo-developers/memberships/kofi"),
    )
    assert code == 1
    assert comments == [f"Approved in {URL}, but applying it failed. DevSecOps has been told."]
    assert issues == {("access-requests", 34): {"labels": ["access-request", "apply-failed"]}}


def test_not_a_request(tmp_path: Path, monkeypatch: Any) -> None:
    _, comments, _ = notify(tmp_path, monkeypatch, {**BOTH, "teams/demo.yaml": KOFI}, "Reason: by hand")
    assert comments == []


def test_no_parent_commit(tmp_path: Path, monkeypatch: Any) -> None:
    _, comments, _ = notify(tmp_path, monkeypatch, BOTH, bot_body("eve", 35), single=True)
    assert comments == [
        f"Approved in {URL}, but not all of it could be applied yet:\n\n"
        "- Repository `pilot-missing` does not exist in test-org.\n\n"
        "This request stays open: I'll comment here when it is done."
    ]


def test_no_parent_commit_done(tmp_path: Path, monkeypatch: Any) -> None:
    _, comments, _ = notify(tmp_path, monkeypatch, {"teams/demo.yaml": KOFI}, bot_body("kofi", 35), single=True)
    assert comments[0].startswith("Done. @kofi's access now, through their teams:")


def test_notify_takes_no_value(tmp_path: Path, monkeypatch: Any) -> None:
    r = run("cli", ["apply", "--notify", "--upload-pack=x"], make_repo(tmp_path, BOTH), FakeGitHub(), monkeypatch)
    assert r.code == 2


HUMAN = [
    {
        "id": 1,
        "user": {"login": "bot", "type": "Bot"},
        "body": "<!-- access-plan -->\nplan",
        "created_at": "2026-01-01T00:00:00Z",
    },
    {
        "id": 2,
        "user": {"login": "ann", "type": "User"},
        "body": "Not needed\nsecond line",
        "created_at": "2026-01-02T00:00:00Z",
    },
    {"id": 3, "user": {"login": "bob", "type": "User"}, "body": "Agree.", "created_at": "2026-01-03T00:00:00Z"},
    {"id": 4, "user": {"login": "cat", "type": "User"}, "body": "  ", "created_at": "2026-01-04T00:00:00Z"},
    {
        "id": 5,
        "user": {"login": "dan", "type": "User"},
        "body": "<!-- access-plan -->x",
        "created_at": "2026-01-05T00:00:00Z",
    },
]


def declined(
    tmp_path: Path, monkeypatch: Any, pull: Pull, comments: list[dict[str, Any]]
) -> tuple[list[str], dict[Any, Any]]:
    g = FakeGitHub("test-org")
    g.add_team("iam", None, {"godc": "MEMBER"})
    pull.files = pull.files or ["teams/demo.yaml"]  # demo's admins: ann and bob
    pull.closed_by = pull.closed_by or "bob"
    g.add_pull("github-access", pull)
    g.comments[("github-access", pull.number)] = list(comments)
    run("cli", ["declined", str(pull.number)], make_repo(tmp_path, BOTH), g, monkeypatch)
    return said(g), changed(g.issues)


def test_declined_quotes_the_latest_human_comment(tmp_path: Path, monkeypatch: Any) -> None:
    said, issues = declined(tmp_path, monkeypatch, app_pull(41, "kofi", 51), HUMAN)
    assert said == ["Declined by @bob in https://github.com/test-org/github-access/pull/41:\n\n> Agree."]
    assert issues == {
        ("access-requests", 51): {
            "labels": ["access-request", "declined"],
            "state": "closed",
            "state_reason": "not_planned",
        }
    }


def test_declined_without_a_reason(tmp_path: Path, monkeypatch: Any) -> None:
    said, _ = declined(tmp_path, monkeypatch, app_pull(42, "kofi", 52), HUMAN[:1])
    assert said == [
        "Declined in https://github.com/test-org/github-access/pull/42 with no reason given. "
        "Ask the product's admins, or open a new request."
    ]


@pytest.mark.parametrize("pull", [app_pull(43, "kofi", 53, merged_at="x"), Pull(44, "cat", "User", "Reason: x")])
def test_declined_does_nothing_for_merged_or_non_requests(tmp_path: Path, monkeypatch: Any, pull: Pull) -> None:
    assert declined(tmp_path, monkeypatch, pull, HUMAN) == ([], {})


def test_declined_with_a_review(tmp_path: Path, monkeypatch: Any) -> None:
    """Reviews carry submitted_at, not created_at: the original stopped with KeyError here."""
    review = {
        "user": {"login": "ann", "type": "User"},
        "body": "No.",
        "state": "COMMENTED",
        "submitted_at": "2026-01-09T00:00:00Z",
    }
    said, _ = declined(tmp_path, monkeypatch, app_pull(45, "kofi", 55, reviews=[review]), HUMAN)
    assert said == ["Declined by @ann in https://github.com/test-org/github-access/pull/45:\n\n> No."]


def test_declined_multi_line_reason_is_quoted(tmp_path: Path, monkeypatch: Any) -> None:
    said, _ = declined(tmp_path, monkeypatch, app_pull(46, "kofi", 56), HUMAN[:2])
    assert said == [
        "Declined by @ann in https://github.com/test-org/github-access/pull/46:\n\n> Not needed\n> second line"
    ]


def test_the_request_is_the_branch_not_the_description(tmp_path: Path, monkeypatch: Any) -> None:
    """The description names request #7; the App's branch is request-51: #51 is told, #7 never."""
    pull = app_pull(47, "kofi", 51)
    pull.body = bot_body("mal", 7) + "\n\nRequest: test-org/access-requests#7"
    said, issues = declined(tmp_path, monkeypatch, pull, HUMAN)
    assert len(said) == 1
    assert list(issues) == [("access-requests", 51)]


def test_a_persons_pull_request_is_no_request(tmp_path: Path, monkeypatch: Any) -> None:
    pull = Pull(48, "cat", "User", bot_body("cat", 7), head_ref="request-7")
    assert declined(tmp_path, monkeypatch, pull, HUMAN) == ([], {})


# ------------------------------------------------------------ no merge is ever missed


def two_merges(tmp_path: Path, monkeypatch: Any) -> tuple[FakeGitHub, Path, str, str]:
    """kofi's request merged, then eve's; HEAD is eve's merge. No apply ran in between."""
    g = drift_org()
    run("cli", ["apply"], make_repo(tmp_path / "applied", BOTH), g, monkeypatch)
    root = make_repo(tmp_path / "repo", BOTH, {**BOTH, "teams/demo.yaml": KOFI}, commit_head=True)
    first = git(root, "rev-parse", "HEAD")
    eve = edit(PILOT, "    members: [eve]", "    members: []").replace("  eve: eve@example.com\n", "")
    (root / "teams" / "pilot.yaml").write_text(eve)
    git(root, "commit", "-qam", "eve leaves")
    second = git(root, "rev-parse", "HEAD")
    merged: dict[str, Any] = {"merged_at": "2026-01-01T00:00:00Z", "state": "closed"}
    g.add_pull("github-access", app_pull(21, "kofi", 31, merge_sha=first, **merged))
    g.add_pull("github-access", app_pull(22, "eve", 32, merge_sha=second, **merged))
    return g, root, first, second


def test_every_merge_since_the_last_run_is_told(tmp_path: Path, monkeypatch: Any) -> None:
    """The run for the first merge was cancelled (GitHub keeps one pending run): the next run tells both."""
    g, root, _, _ = two_merges(tmp_path, monkeypatch)
    r = run("cli", ["apply", "--notify"], root, g, monkeypatch)
    assert r.code == 0
    assert told(g) == [31, 32]
    assert changed(g.issues)[("access-requests", 31)]["state"] == "closed"
    again = run("cli", ["apply", "--notify"], root, g, monkeypatch)  # the schedule: nothing twice
    assert [w for w in again.writes if "access-requests" in w] == []


def test_a_merge_not_yet_applied_is_not_told(tmp_path: Path, monkeypatch: Any) -> None:
    g, root, first, _ = two_merges(tmp_path, monkeypatch)
    git(root, "checkout", "-q", first)  # this run applies the first merge only
    run("cli", ["apply", "--notify"], root, g, monkeypatch)
    assert told(g) == [31]


def test_a_failure_is_told_only_to_requests_it_concerns(tmp_path: Path, monkeypatch: Any) -> None:
    """Applying failed for demo (kofi's request): eve's pilot request is done; kofi hears of the failure once."""
    g, root, _, _ = two_merges(tmp_path, monkeypatch)
    g.fail[("PUT", "/orgs/test-org/teams/demo-developers/memberships/kofi")] = [422, 422]
    r = run("cli", ["apply", "--notify"], root, g, monkeypatch)
    assert r.code == 1
    assert said(g, 31) == [f"Approved in {URL}, but applying it failed. DevSecOps has been told."]
    assert said(g, 32)[0].startswith("Done. @eve")
    run("cli", ["apply", "--notify"], root, g, monkeypatch)  # fails again: not told twice
    assert len(said(g, 31)) == 1
    run("cli", ["apply", "--notify"], root, g, monkeypatch)  # works now: told it is done
    assert said(g, 31)[-1].startswith("Done. @kofi's access now")
    assert changed(g.issues)[("access-requests", 31)] == {
        "labels": ["access-request", "done"],
        "state": "closed",
        "state_reason": "completed",
    }


def test_declined_quotes_only_who_could_approve(tmp_path: Path, monkeypatch: Any) -> None:
    """cat (not an admin of demo, not in iam) wrote last: their words are not the decision; bob's are."""
    words = [
        *HUMAN,
        {"id": 9, "user": {"login": "cat", "type": "User"}, "body": "Rejected!", "created_at": "2026-02-01"},
    ]
    said, _ = declined(tmp_path, monkeypatch, app_pull(49, "kofi", 59), words)
    assert said == ["Declined by @bob in https://github.com/test-org/github-access/pull/49:\n\n> Agree."]


def test_declined_quotes_the_backup_team(tmp_path: Path, monkeypatch: Any) -> None:
    words = [*HUMAN, {"id": 9, "user": {"login": "GodC", "type": "User"}, "body": "No.", "created_at": "2026-02-01"}]
    said, _ = declined(tmp_path, monkeypatch, app_pull(50, "kofi", 60), words)
    assert said == ["Declined by @godc in https://github.com/test-org/github-access/pull/50:\n\n> No."]


def test_declined_by_someone_else_only(tmp_path: Path, monkeypatch: Any) -> None:
    words = [{"id": 9, "user": {"login": "cat", "type": "User"}, "body": "No way", "created_at": "2026-02-01"}]
    said, _ = declined(tmp_path, monkeypatch, app_pull(51, "kofi", 61), words)
    assert said[0].startswith("Declined in https://github.com/test-org/github-access/pull/51 with no reason given.")


def test_a_quoted_comment_notifies_nobody(tmp_path: Path, monkeypatch: Any) -> None:
    words = [{"id": 9, "user": {"login": "ann", "type": "User"}, "body": "No, ask @org/iam", "created_at": "2026-02"}]
    said, _ = declined(tmp_path, monkeypatch, app_pull(52, "kofi", 62), words)
    assert said == ["Declined by @ann in https://github.com/test-org/github-access/pull/52:\n\n> No, ask @​org/iam"]


def test_a_merge_more_than_a_hundred_pull_requests_back_is_told(tmp_path: Path, monkeypatch: Any) -> None:
    """150 pull requests were closed since kofi's was merged: the catch-up reads back far enough."""
    g, root, _, _ = two_merges(tmp_path, monkeypatch)
    for n in range(100, 250):
        g.add_pull("github-access", Pull(n, "cat", "User", "Reason: x", state="closed"))
    run("cli", ["apply", "--notify"], root, g, monkeypatch)
    assert told(g) == [31, 32]


def test_the_catch_up_stops_at_the_last_applied_commit(tmp_path: Path, monkeypatch: Any) -> None:
    """Pull requests last updated before the commit applied before were merged before it: not read further."""
    g, root, _, _ = two_merges(tmp_path, monkeypatch)
    for n in range(100, 250):
        g.add_pull("github-access", Pull(n, "cat", "User", "x", state="closed", updated_at="2025-01-01T00:00:00Z"))
    g.tags["access-applied"] = git(root, "rev-parse", "HEAD~1")
    r = run("cli", ["apply", "--notify"], root, g, monkeypatch)
    assert r.code == 0
    assert told(g) == []  # 21 and 22 sort after the 150 older ones here: proof that page 2 was not read
    assert not [c for c in g.calls if "page=2" in c.path and "/pulls" in c.path]


def test_a_notice_is_never_posted_twice(tmp_path: Path, monkeypatch: Any) -> None:
    """Closing the request failed after the comment was posted: the next run closes it without a second one."""
    g, root, _, _ = two_merges(tmp_path, monkeypatch)
    g.fail[("PATCH", "/repos/test-org/access-requests/issues/31")] = [422]
    from ghaccess.github import GitHubError

    with pytest.raises(GitHubError, match="issues/31: HTTP 422"):
        run("cli", ["apply", "--notify"], root, g, monkeypatch)
    assert len(said(g, 31)) == 1
    run("cli", ["apply", "--notify"], root, g, monkeypatch)
    assert len(said(g, 31)) == 1
    assert changed(g.issues)[("access-requests", 31)]["state"] == "closed"
    assert g.comments[("access-requests", 31)][-1]["body"].startswith("<!-- access-notify 21 done -->\n")


@pytest.mark.parametrize("closer", ["bob", "godc", "kofi"])
def test_a_request_is_declined_by_a_decider_or_withdrawn_by_its_requester(
    tmp_path: Path, monkeypatch: Any, closer: str
) -> None:
    said_, issues = declined(tmp_path, monkeypatch, app_pull(41, "kofi", 51, closed_by=closer), HUMAN)
    assert len(said_) == 1
    assert issues[("access-requests", 51)]["state"] == "closed"


def test_someone_else_closing_it_decides_nothing(tmp_path: Path, monkeypatch: Any) -> None:
    """cat can close pull requests here (Triage) but is not demo's admin, the backup team or the requester."""
    g = FakeGitHub("test-org")
    g.add_team("iam", None, {"godc": "MEMBER"})
    pull = app_pull(41, "kofi", 51, files=["teams/demo.yaml"], closed_by="cat", state="closed")
    g.add_pull("github-access", pull)
    r = run("cli", ["declined", "41"], make_repo(tmp_path, BOTH), g, monkeypatch)
    assert r.code == 0
    assert said(g) == []
    assert changed(g.issues) == {}
    assert g.pulls[("github-access", 41)].state == "open"
    assert g.comments[("github-access", 41)][-1]["body"] == (
        "Closed by @cat, who can't decide this request: only the product's admins, the `iam` team or the "
        "requester can. I reopened it."
    )
