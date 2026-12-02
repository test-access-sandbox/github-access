"""Shared test data: an access repository on disk, a fake org that has drifted from it, and a runner."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fake_github import FakeGitHub, Pull

CONFIG = """\
org: test-org
access_repo: github-access
request_repo: access-requests
everyone_team: everyone
backup_team: iam
keep_teams: [legacy-keep]
"""

DEMO = """\
product: demo
mode: enforce
infrastructure: [demo-infra]
people:
  ann: ann@example.com
  bob: bob@example.com
  cat: cat@example.com
  dan: dan@example.com
  ghost: ghost@example.com
teams:
  demo:
    permission: read
    repositories: [demo-api, demo-infra, demo-web]
    members: []
  demo-developers:
    parent: demo
    permission: write
    repositories: [demo-api, demo-web]
    members: [cat, ghost]
  demo-maintainers:
    parent: demo
    permission: maintain
    repositories: [demo-api, demo-infra, demo-web]
    members: [dan]
  demo-admins:
    parent: demo
    permission: admin
    repositories: [demo-api, demo-infra, demo-web]
    members: [ann, bob]
outside_collaborators:
  - login: bob-ext
    repository: demo-api
    permission: write
    sponsor: ann
    reason: contractor
    expires: 2099-01-01
  - login: dave-ext
    repository: demo-web
    permission: read
    sponsor: ann
    reason: auditor
    expires: 2099-01-01
"""

DEMO_NO_OUTSIDE = DEMO.split("outside_collaborators:")[0] + "outside_collaborators: []\n"

PILOT = """\
product: pilot
people:
  ann: ann@example.com
  eve: eve@example.com
teams:
  pilot:
    permission: read
    repositories: [pilot-api, pilot-missing]
    members: [eve]
  pilot-admins:
    parent: pilot
    permission: admin
    repositories: [pilot-api, pilot-missing]
    members: [ann]
"""

BAD = """\
product: bad
mode: sometimes
owners: [x]
infrastructure: [bad-infra]
people:
  -bad-: nomail
  ok-person: ok@example.com
teams:
  bad:
    parent: bad-admins
    permission: read
    repositories: [demo-api]
    members: [ok-person, ok-person]
  everyone:
    parent: bad
    permission: read
  wrong-name:
    parent: bad
    permission: write
  bad-developers:
    parent: bad
    permission: write
    repositories: [bad-infra]
    members: [stranger]
  bad-maintainers:
    parent: nowhere
    permission: maintain
    members: [ok-person, a, b, c]
  bad-x:
    parent: bad
    permission: admin
  bad-y:
    parent: bad
    permission: maintain
  bad-z:
    parent: bad
    permission: superuser
outside_collaborators:
  - login: out1
    repository: bad-infra
    permission: admin
    sponsor: stranger
    expires: 2001-01-01
  - {}
"""


BOTH = {"teams/demo.yaml": DEMO, "teams/pilot.yaml": PILOT}
APP = "access-bot[bot]"
# A commit the App made through the API: authored by the App and verified by GitHub.
BOT_COMMITS = [
    {
        "author": {"login": APP, "type": "Bot"},
        "committer": {"login": APP, "type": "Bot"},
        "commit": {"verification": {"verified": True, "reason": "valid"}},
    }
]


def edit(text: str, old: str, new: str) -> str:
    assert old in text, old
    return text.replace(old, new, 1)


def join(text: str, team_line: str, login: str) -> str:
    """Add `login` to the members list `team_line` (e.g. "members: [cat, ghost]") and to people."""
    members = team_line[:-1] + (", " if not team_line.endswith("[]") else "") + login + "]"
    text = edit(text, team_line, members.replace("[, ", "["))
    return edit(text, "people:\n", f"people:\n  {login}: {login}@example.com\n")


def bot_body(who: str, n: int = 5) -> str:
    """A pull request body as the request bot writes it."""
    return (
        f"**change**\n\nRequested by @{who}: join as a developer.\n\nReason: x\n\n> x\n\n"
        f"Request: test-org/access-requests#{n}\n\n---\nnote"
    )


def app_pull(number: int, who: str, request: int = 5, **kw: Any) -> Pull:
    """A pull request the App opened for request issue `request`, which `who` opened. Only the App committed."""
    kw.setdefault("commits", BOT_COMMITS)
    return Pull(number, APP, "Bot", bot_body(who, request), head_ref=f"request-{request}", request_author=who, **kw)


def drift_org(n_members: int = 20) -> FakeGitHub:
    """An org that differs from DEMO and PILOT in every way the plan handles."""
    g = FakeGitHub("test-org")
    extra = [f"m{i:03d}" for i in range(n_members)]
    g.members = {"ann", "bob", "cat", "dan", "eve", "owner1", "zed", "alice", "kofi", "lia", "godc", *extra}
    g.owners = {"owner1", "bob"}
    everyone = {m: "MEMBER" for m in g.members if m != extra[-1]}
    everyone["left-org"] = "MEMBER"
    g.add_team("everyone", None, everyone)
    g.add_team("demo")
    g.add_team("demo-developers", None, {"cat": "MEMBER"})
    g.add_team("demo-admins", "demo", {"ann": "MAINTAINER", "bob": "MAINTAINER", "zed": "MEMBER"})
    g.add_team("pilot", None, {"eve": "MEMBER", "alice": "MEMBER"})
    g.add_team("old-team")
    g.add_team("legacy-keep")
    g.add_team("old-pilot")
    g.add_team("iam", None, {"owner1": "MEMBER", "godc": "MEMBER"})
    g.add_repo(
        "demo-api",
        teams={
            "demo": "pull",
            "demo-developers": "pull",
            "demo-admins": "admin",
            "old-team": "push",
            "legacy-keep": "pull",
        },
        direct={"alice": "write", "bob-ext": "read"},
        outside={"bob-ext"},
    )
    g.add_repo("demo-infra", teams={"demo": "pull", "demo-developers": "pull", "demo-admins": "admin"})
    g.add_repo("demo-web", invites={"carl": 77})
    g.add_repo("pilot-api", teams={"pilot": "pull", "old-pilot": "push"}, direct={"zed": "admin"}, invites={"yan": 88})
    g.add_repo("access-requests")
    g.add_repo("github-access", teams={"demo-admins": "push", "random": "push"})
    for i in range(5):
        g.add_repo(f"other{i}")
    g.users["access-bot[bot]"] = 41898282
    return g


def git(root: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    cmd = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, env=env).stdout.strip()


def write_files(root: Path, files: dict[str, str]) -> None:
    teams = root / "teams"
    if teams.exists():
        for f in teams.iterdir():
            f.unlink()
    teams.mkdir(parents=True, exist_ok=True)
    for rel, text in {"config.yaml": CONFIG, **files}.items():
        (root / rel).write_text(text)


def make_repo(root: Path, base: dict[str, str], head: dict[str, str] | None = None, commit_head: bool = False) -> Path:
    """A git repository: `base` committed on main; `head` in the worktree, committed if asked."""
    write_files(root, base)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    if head is not None:
        write_files(root, head)
        if commit_head:
            git(root, "add", "-A")
            git(root, "commit", "-qm", "head")
    return root


def _is_commit(root: Path, sha: str) -> bool:
    r = subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True)
    return bool(sha) and r.returncode == 0


@dataclass
class Result:
    code: int | str
    out: str
    err: str
    summary: str
    writes: list[str]
    reads: int


def run(
    module: str,
    argv: list[str],
    root: Path,
    gh: FakeGitHub,
    monkeypatch: Any,
    env: dict[str, str] | None = None,
) -> Result:
    """Run a command's main() against the fake GitHub, the way the workflows run it."""
    import importlib

    summary = root / "summary.md"
    if summary.exists():
        summary.unlink()
    monkeypatch.delenv("STATUS_TOKEN", raising=False)
    for k, v in {
        "GH_TOKEN": "app-token",
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_RUN_ID": "123",
        "GITHUB_SERVER_URL": "https://github.com",
        "APP_SLUG": "access-bot",
        **(env or {}),
    }.items():
        monkeypatch.setenv(k, v)
    if argv[:1] == ["apply"] and gh.bootstrapped and not _is_commit(root, gh.tags.get("access-applied", "")):
        gh.tags["access-applied"] = git(root, "rev-list", "--max-parents=0", "HEAD")  # set up from the first commit
    mod = importlib.import_module(f"ghaccess.{module}")
    start = len(gh.calls)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code: int | str = mod.main(argv, root=str(root), transport=gh)
        except SystemExit as e:
            code = e.code if isinstance(e.code, (int, str)) else 0
    calls = gh.calls[start:]
    reads = [c for c in calls if c.method == "GET" or c.path == "/graphql"]
    writes = [f"{c.method} {c.path} {json.dumps(c.body, sort_keys=True)} [{c.token}]" for c in calls if c not in reads]
    return Result(
        code, out.getvalue(), err.getvalue(), summary.read_text() if summary.exists() else "", writes, len(reads)
    )
