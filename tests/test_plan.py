"""plan and apply: what changes GitHub, in what order, and how few API calls it takes to find out."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from ghaccess.github import GitHubClient
from ghaccess.plan import diff
from ghaccess.state import OrgState, TeamState

from fake_github import FakeGitHub, Pull
from helpers import BOTH, CONFIG, DEMO, PILOT, drift_org, edit, git, join, make_repo, run

GOLDEN = Path(__file__).parent / "golden"
CFG = yaml.safe_load(CONFIG)


def files_of(**texts: str) -> dict[str, Any]:
    return {f"teams/{k}.yaml": yaml.safe_load(v) for k, v in texts.items()}


def test_plan_golden(tmp_path: Path, monkeypatch: Any) -> None:
    """The plan for an org that drifted in every way, exactly as the original access.py wrote it."""
    r = run("cli", ["plan"], make_repo(tmp_path, BOTH), drift_org(), monkeypatch)
    assert r.code == 0
    assert r.out == (GOLDEN / "plan_drift.md").read_text()
    assert r.summary == r.out
    assert r.writes == []


def test_plan_comment_created_then_updated(tmp_path: Path, monkeypatch: Any) -> None:
    root, g = make_repo(tmp_path, BOTH), drift_org()
    g.add_pull("github-access", Pull(7, "ann"))
    first = run("cli", ["plan", "--comment-pr", "7"], root, g, monkeypatch)
    assert [w.split(" {")[0] for w in first.writes] == ["POST /repos/test-org/github-access/issues/7/comments"]
    body = g.comments[("github-access", 7)][0]["body"]
    assert body.startswith("<!-- access-plan -->\n### What merging this changes in GitHub\n")
    assert body.endswith(
        "\n\n<sub>Compared with GitHub as it is now. Updated on every push to this pull request.</sub>"
    )
    second = run("cli", ["plan", "--comment-pr", "7"], root, g, monkeypatch)
    assert [w.split(" {")[0] for w in second.writes] == [
        f"PATCH /repos/test-org/github-access/issues/comments/{g.comments[('github-access', 7)][0]['id']}"
    ]


def test_apply_golden_then_nothing_left(tmp_path: Path, monkeypatch: Any) -> None:
    root, g = make_repo(tmp_path, BOTH), drift_org()
    r = run("cli", ["apply"], root, g, monkeypatch)
    assert r.code == 0
    assert r.writes == (GOLDEN / "apply_drift_writes.txt").read_text().splitlines()
    assert r.out.startswith("done: Move team `demo-developers` under `demo`\ndone: Create team `demo-maintainers`")
    assert r.summary.startswith("### Applied\n\n- Move team `demo-developers` under `demo`\n")
    again = run("cli", ["plan"], root, g, monkeypatch)
    assert "Nothing: GitHub already matches the files." in again.out
    assert "**Held (additive mode): what `mode: enforce` would remove**" in again.out
    assert run("cli", ["apply"], root, g, monkeypatch).writes == []


def test_apply_carries_on_after_a_failure(tmp_path: Path, monkeypatch: Any) -> None:
    g = drift_org()
    g.teams["demo-developers"].members.pop("cat")
    g.fail[("PUT", "/orgs/test-org/teams/demo-developers/memberships/cat")] = [422]
    r = run("cli", ["apply"], make_repo(tmp_path, BOTH), g, monkeypatch)
    assert r.code == 1
    failed = 'FAILED: Add @cat to `demo-developers`: PUT /orgs/test-org/teams/demo-developers/memberships/cat: HTTP 422 {"message": "injected 422"}'
    assert failed in r.out.splitlines()
    assert r.out.splitlines()[-1] == "done: Invite outside collaborator @dave-ext to `demo-web` with Read"
    assert r.summary.rstrip().endswith("- Failed: " + failed.removeprefix("FAILED: "))


def test_apply_carries_on_when_a_parent_team_cannot_be_created(tmp_path: Path, monkeypatch: Any) -> None:
    """The original stopped with KeyError: its children's steps now fail, and the rest still runs."""
    g = drift_org()
    g.teams.pop("demo")
    g.fail[("POST", "/orgs/test-org/teams")] = [422]
    r = run("cli", ["apply"], make_repo(tmp_path, BOTH), g, monkeypatch)
    assert r.code == 1
    lines = r.out.splitlines()
    assert lines[0].startswith("FAILED: Create team `demo`: POST /orgs/test-org/teams: HTTP 422")
    assert (
        "FAILED: Create team `demo-maintainers` under `demo`: POST /orgs/test-org/teams: team `demo` does not exist"
        in lines
    )
    assert "done: Create team `pilot-admins` under `pilot`" in lines
    assert lines[-1] == "done: Invite outside collaborator @dave-ext to `demo-web` with Read"


def test_created_parent_id_is_used_for_children(tmp_path: Path, monkeypatch: Any) -> None:
    g = drift_org()
    for slug in ("demo", "demo-developers", "demo-admins"):
        g.teams.pop(slug)
    run("cli", ["apply"], make_repo(tmp_path, BOTH), g, monkeypatch)
    demo_id = g.teams["demo"].id
    for child in ("demo-developers", "demo-maintainers", "demo-admins"):
        assert g.teams[child].parent == "demo"
    posts = [c.body for c in g.calls if c.method == "POST" and c.path == "/orgs/test-org/teams"]
    assert posts[0] == {"name": "demo", "privacy": "closed"}
    assert {p["parent_team_id"] for p in posts[1:4]} == {demo_id}


def test_additive_holds_removals_enforce_makes_them(tmp_path: Path, monkeypatch: Any) -> None:
    enforced = edit(PILOT, "product: pilot\n", "product: pilot\nmode: enforce\n")
    held = run("cli", ["plan"], make_repo(tmp_path / "a", BOTH), drift_org(), monkeypatch).out
    made = run(
        "cli", ["plan"], make_repo(tmp_path / "b", {**BOTH, "teams/pilot.yaml": enforced}), drift_org(), monkeypatch
    ).out
    removals = [
        "Remove @alice from `pilot` (not in the file)",
        "Remove `old-pilot` from `pilot-api` (now Write; not in any file)",
        "Remove the direct grant of @zed on `pilot-api` (admin)",
        "Cancel the invitation of @yan to `pilot-api`",
    ]
    held_part = held.split("**Held")[1]
    for line in removals:
        assert f"- {line}" in held_part
        assert f"- {line}" in made
    assert "**Held" not in made
    assert "Additive mode:" not in made


def test_diff_is_pure() -> None:
    """The plan can be worked out from a hand-made state, with no GitHub at all."""
    now = OrgState(
        members={"ann", "bob", "dan", "cat", "x"},
        owners={"bob"},
        teams={
            "demo": TeamState(1, None, {}),
            "demo-developers": TeamState(2, "demo", {"cat": "MEMBER"}),
            "demo-maintainers": TeamState(3, "demo", {"dan": "MEMBER"}),
            "demo-admins": TeamState(4, "demo", {"ann": "MEMBER", "bob": "MAINTAINER"}),
            "everyone": TeamState(5, None, dict.fromkeys(("ann", "bob", "dan", "cat", "x"), "MEMBER")),
            "iam": TeamState(6, None, {"godc": "MEMBER"}),
        },
        existing_repos={"demo-api", "demo-infra", "demo-web", "access-requests", "github-access"},
        repos={
            "demo-api": {
                "demo": "pull",
                "demo-developers": "push",
                "demo-maintainers": "maintain",
                "demo-admins": "admin",
            },
            "demo-infra": {
                "demo": "pull",
                "demo-maintainers": "maintain",
                "demo-admins": "admin",
                "demo-developers": "pull",
            },
            "demo-web": {
                "demo": "pull",
                "demo-developers": "push",
                "demo-maintainers": "maintain",
                "demo-admins": "admin",
            },
            "access-requests": {"everyone": "pull", "iam": "push"},
            "github-access": {"demo-admins": "triage", "iam": "admin"},  # iam above Write: never lowered
        },
        direct={
            "demo-api": {"bob-ext": "write"},
            "demo-infra": {},
            "demo-web": {},
            "github-access": {},
            "access-requests": {},
        },
        invites={
            "demo-api": {},
            "demo-infra": {},
            "demo-web": {"dave-ext": 9},
            "github-access": {},
            "access-requests": {},
        },
    )
    p = diff(CFG, files_of(demo=DEMO), now)
    assert [s.description for s in p.steps] == []
    assert p.held == []
    assert p.notes == [
        "@ghost is not a member of test-org, so is not added to `demo-developers`. Invite them to the org first.",
        "Org owners have Admin on `access-requests` whatever its teams: @bob.",
        "Org owners have Admin on `github-access` whatever its teams: @bob.",
    ]


def test_inherited_access_and_keep_teams_are_left_alone(tmp_path: Path, monkeypatch: Any) -> None:
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), drift_org(), monkeypatch).out
    assert "`demo-developers` from `demo-infra`" not in out  # Read through its parent `demo`
    assert "- `legacy-keep` keeps Read on `demo-api` (keep_teams in config.yaml)." in out
    assert "- Remove `random` from `github-access` (now Write; not in any file)" in out  # enforced


def test_large_team_is_read_in_full(tmp_path: Path, monkeypatch: Any) -> None:
    """The original read the first 100 members of each team, so it re-added everyone else on every run."""
    g = drift_org(n_members=250)
    g.teams["everyone"].members = dict.fromkeys(g.members, "MEMBER")
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), g, monkeypatch).out
    assert "to `everyone`" not in out


def scale_org(teams: int, repos: int, members: int, products: int) -> tuple[FakeGitHub, dict[str, str]]:
    """A large org, with `products` product files of 4 teams and 3 repositories each, already applied."""
    g = FakeGitHub("test-org")
    g.members = {f"u{i:03d}" for i in range(members)}
    g.add_team("everyone", None, dict.fromkeys(g.members, "MEMBER"))
    for i in range(teams):
        g.add_team(f"legacy-{i:03d}")
    for i in range(repos):
        g.add_repo(f"repo-{i:04d}")
    g.add_repo("access-requests", teams={"everyone": "pull"})
    g.add_repo("github-access")
    files = {}
    for p in range(products):
        name = f"prod{p:02d}"
        rs = [f"{name}-api", f"{name}-web", f"{name}-infra"]
        files[f"teams/{name}.yaml"] = yaml.safe_dump(
            {
                "product": name,
                "infrastructure": [rs[2]],
                "people": {"u001": "u1@example.com", "u002": "u2@example.com"},
                "teams": {
                    name: {"permission": "read", "repositories": rs, "members": ["u002"]},
                    f"{name}-developers": {
                        "parent": name,
                        "permission": "write",
                        "repositories": rs[:2],
                        "members": [],
                    },
                    f"{name}-maintainers": {
                        "parent": name,
                        "permission": "maintain",
                        "repositories": rs,
                        "members": [],
                    },
                    f"{name}-admins": {"parent": name, "permission": "admin", "repositories": rs, "members": ["u001"]},
                },
            }
        )
        g.add_team(name, None, {"u002": "MEMBER"})
        for suffix in ("-developers", "-maintainers", "-admins"):
            g.add_team(name + suffix, name, {"u001": "MEMBER"} if suffix == "-admins" else {})
        for r in rs:
            perms = {name: "pull", f"{name}-maintainers": "maintain", f"{name}-admins": "admin"}
            if r != rs[2]:
                perms[f"{name}-developers"] = "push"
            g.add_repo(r, teams=perms)
        g.repos["github-access"].teams[f"{name}-admins"] = "triage"
    g.repos["github-access"].teams["iam"] = "push"
    g.repos["access-requests"].teams["iam"] = "push"
    g.add_team("iam")
    return g, files


def test_plan_api_calls_at_scale(tmp_path: Path, monkeypatch: Any) -> None:
    """240 members, 400 teams, 1200 repositories, 10 products: no call per org team or per org repository."""
    g, files = scale_org(teams=400, repos=1200, members=240, products=10)
    r = run("cli", ["plan"], make_repo(tmp_path, files), g, monkeypatch)
    assert "Nothing: GitHub already matches the files." in r.out, r.out
    graphql = [c for c in g.calls if c.path == "/graphql"]
    # members (3 pages) + owners (1) + teams (41 / 25 = 2 queries, + 2 more pages for `everyone`)
    # + the org (1) + repositories (32 / 50 = 1 query) + 3 calls per managed or special repository (30 + 2)
    assert len(graphql) == 5
    assert r.reads == 3 + 1 + 1 + 5 + 32 * 3
    assert not any(
        c.path.startswith("/orgs/test-org/repos") or c.path.startswith("/orgs/test-org/teams?") for c in g.calls
    )


def test_team_and_repo_lookups_are_batched() -> None:
    from ghaccess.state import existing_repos, fetch_teams

    g = FakeGitHub("test-org")
    for i in range(60):
        g.add_team(f"t{i:02d}", members={"a": "MEMBER"})
    g.add_repo("Exact")
    gh = GitHubClient("t", transport=g)
    teams = fetch_teams(gh, "test-org", [f"t{i:02d}" for i in range(60)] + ["missing"])
    assert len(teams) == 60
    assert len(g.calls) == 3  # 61 teams, 25 per query
    assert existing_repos(gh, "test-org", ["Exact", "exact", "nope"]) == {"Exact"}  # names compared exactly
    body = json.dumps([c.body for c in g.calls])
    assert "missing" in body


def test_admins_triage_the_access_repo_and_the_backup_team_writes(tmp_path: Path, monkeypatch: Any) -> None:
    """Write lets a branch's workflow use the App's key: admins get Triage, to review and to close (decline)."""
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), drift_org(), monkeypatch).out
    assert "- Give `demo-admins` Triage on `github-access` (now Write)\n" in out
    assert "- Give `pilot-admins` Triage on `github-access`\n" in out
    assert "- Give `iam` Write on `github-access`\n" in out


def test_admins_level_on_the_access_repo_is_a_setting(tmp_path: Path, monkeypatch: Any) -> None:
    root = make_repo(tmp_path, BOTH)
    (root / "config.yaml").write_text(CONFIG + "admins_on_access_repo: read\n")
    out = run("cli", ["plan"], root, drift_org(), monkeypatch).out
    assert "- Give `demo-admins` Read on `github-access` (now Write)\n" in out
    (root / "config.yaml").write_text(CONFIG + "admins_on_access_repo: admin\n")
    r = run("cli", ["check"], root, drift_org(), monkeypatch)
    assert r.code == 1
    assert "- config.yaml: `admins_on_access_repo` must be one of read, triage, write" in r.out


NEW_TEAM = edit(
    DEMO, "  demo-admins:\n", "  old-team:\n    parent: demo\n    permission: read\n    members: []\n  demo-admins:\n"
)


def test_an_existing_team_is_not_taken_over(tmp_path: Path, monkeypatch: Any) -> None:
    """`old-team` exists in GitHub and is in no file on main: a pull request may not adopt it quietly."""
    root = make_repo(tmp_path, BOTH, {**BOTH, "teams/demo.yaml": NEW_TEAM.replace("old-team", "demo-old")}, True)
    g = drift_org()
    g.add_team("demo-old")
    g.add_pull("github-access", Pull(7, "ann"))
    r = run("cli", ["plan", "--base", "HEAD~1", "--comment-pr", "7"], root, g, monkeypatch)
    assert r.code == 1
    assert r.out.startswith(
        "### Refused\n\n- Team `demo-old` already exists in GitHub and is in no product file on main. Taking it "
        "over would keep its members and access. If that is intended, the `iam` team adds `demo-old` to "
        "`adopt_teams` in config.yaml first.\n"
    )
    assert "### Refused" in g.comments[("github-access", 7)][0]["body"]


def test_apply_compares_with_the_last_commit_applied(tmp_path: Path, monkeypatch: Any) -> None:
    """The pull request's checks passed before `demo-old` was made by hand. apply compares with the commit it last
    applied (the tag), not with whatever started it: `demo-old` is refused, demo's changes wait, pilot's go ahead,
    and the tag stays where it was."""
    pilot = join(PILOT, "    members: [eve]", "kofi")
    head = {"teams/demo.yaml": NEW_TEAM.replace("old-team", "demo-old"), "teams/pilot.yaml": pilot}
    root = make_repo(tmp_path, BOTH, head, True)
    g = drift_org()
    run("cli", ["apply"], make_repo(tmp_path / "before", BOTH), g, monkeypatch)
    g.tags["access-applied"] = git(root, "rev-parse", "HEAD~1")
    g.add_team("demo-old")
    r = run("cli", ["apply"], root, g, monkeypatch)
    assert r.code == 1
    assert "REFUSED: Team `demo-old` already exists in GitHub and is in no product file applied before." in r.out
    assert r.writes == ['PUT /orgs/test-org/teams/pilot/memberships/kofi {"role": "member"} [app-token]']
    assert "- Not applied: Team `demo-old` already exists" in r.summary
    assert g.tags["access-applied"] == git(root, "rev-parse", "HEAD~1")
    (root / "config.yaml").write_text(CONFIG + "adopt_teams: [demo-old]\n")
    git(root, "commit", "-qam", "adopt demo-old")
    again = run("cli", ["apply"], root, g, monkeypatch)
    assert again.code == 0
    assert any("demo-old" in w for w in again.writes)
    assert g.tags["access-applied"] == git(root, "rev-parse", "HEAD")


def test_the_first_apply_takes_over_only_the_teams_in_adopt_teams(tmp_path: Path, monkeypatch: Any) -> None:
    """No tag yet: nothing was ever applied, so every team that already exists is someone else's until the
    backup team lists it. The run makes no change to products with such a team, and makes no tag."""
    g = drift_org()
    g.bootstrapped = False
    root = make_repo(tmp_path, BOTH)
    r = run("cli", ["apply"], root, g, monkeypatch)
    assert r.code == 1
    assert "REFUSED: Team `demo` already exists" in r.out
    assert "REFUSED: Team `pilot` already exists" in r.out
    assert not [w for w in r.writes if "/teams/demo" in w or "/teams/pilot" in w]
    assert g.tags == {}
    adopt = "adopt_teams: [demo, demo-developers, demo-admins, pilot]\n"
    (root / "config.yaml").write_text(CONFIG + adopt)
    git(root, "commit", "-qam", "adopt")
    ok = run("cli", ["apply"], root, g, monkeypatch)
    assert ok.code == 0, ok.out
    assert ok.writes[-1] == (
        'POST /repos/test-org/github-access/git/refs {"ref": "refs/tags/access-applied", "sha": '
        f'"{git(root, "rev-parse", "HEAD")}"}} [app-token]'
    )


def test_the_tag_is_written_with_its_own_token(tmp_path: Path, monkeypatch: Any) -> None:
    g = drift_org()
    root = make_repo(tmp_path, BOTH, {**BOTH, "teams/pilot.yaml": join(PILOT, "    members: [eve]", "kofi")}, True)
    r = run("cli", ["apply"], root, g, monkeypatch, env={"APPLIED_TOKEN": "tag-token"})
    assert r.code == 0
    tagged = [w for w in r.writes if "/git/" in w]
    assert tagged[-1] == (
        f'PATCH /repos/test-org/github-access/git/refs/tags/access-applied {{"force": true, "sha": '
        f'"{git(root, "rev-parse", "HEAD")}"}} [tag-token]'
    )
    assert all(w.endswith("[tag-token]") for w in tagged)  # the managed-teams record too


def test_a_team_named_in_adopt_teams_is_taken_over(tmp_path: Path, monkeypatch: Any) -> None:
    root = make_repo(tmp_path, BOTH, {**BOTH, "teams/demo.yaml": NEW_TEAM.replace("old-team", "demo-old")}, True)
    (root / "config.yaml").write_text(CONFIG + "adopt_teams: [demo-old]\n")
    g = drift_org()
    g.add_team("demo-old")
    r = run("cli", ["plan", "--base", "HEAD~1"], root, g, monkeypatch)
    assert r.code == 0
    assert "Refused" not in r.out


def test_teams_on_main_and_new_teams_are_not_refused(tmp_path: Path, monkeypatch: Any) -> None:
    root = make_repo(tmp_path, BOTH, {**BOTH, "teams/demo.yaml": NEW_TEAM.replace("old-team", "demo-new")}, True)
    r = run("cli", ["plan", "--base", "HEAD~1"], root, drift_org(), monkeypatch)
    assert r.code == 0
    assert "- Create team `demo-new` under `demo`" in r.out


def test_the_machinery_repositories_are_enforced(tmp_path: Path, monkeypatch: Any) -> None:
    """Whatever the products' modes: only the backup team, the admins, everyone and keep_teams; no direct grants."""
    g = drift_org()
    g.repos["github-access"].direct = {"mallory": "admin"}
    g.repos["github-access"].teams["legacy-keep"] = "push"
    g.repos["access-requests"].invites = {"eve2": 91}
    g.repos["access-requests"].teams["helpers"] = "maintain"
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), g, monkeypatch).out
    assert "- Remove the direct grant of @mallory on `github-access` (admin)\n" in out
    assert "- Cancel the invitation of @eve2 to `access-requests`\n" in out
    assert "- Remove `helpers` from `access-requests` (now Maintain; not in any file)\n" in out
    assert "- `legacy-keep` keeps Write on `github-access` (keep_teams in config.yaml).\n" in out
    assert "- Org owners have Admin on `github-access` whatever its teams: @bob, @owner1.\n" in out
    assert "- The org's base permission gives every member read on `access-requests`.\n" in out
    assert "Remove `iam`" not in out
    assert "Remove `everyone`" not in out


def test_nothing_is_removed_from_the_machinery_without_the_backup_team(tmp_path: Path, monkeypatch: Any) -> None:
    """No lock-out: with no backup team in GitHub, the access and request repositories lose nothing."""
    g = drift_org()
    del g.teams["iam"]
    g.repos["github-access"].direct = {"mallory": "admin"}
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), g, monkeypatch).out
    assert "mallory" not in out
    assert "Remove `random`" not in out
    assert (
        "- Nothing is removed from `github-access`: the backup team `iam` does not exist or has nobody in it, and "
        "it must keep access." in out
    )


def test_nothing_is_removed_from_the_machinery_while_the_backup_team_is_empty(tmp_path: Path, monkeypatch: Any) -> None:
    g = drift_org()
    g.teams["iam"].members.clear()
    g.repos["github-access"].direct = {"mallory": "admin"}
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), g, monkeypatch).out
    assert "mallory" not in out
    assert "Remove `random`" not in out
    assert "the backup team `iam` does not exist or has nobody in it" in out


def test_no_removal_on_the_machinery_when_the_backup_teams_grant_fails(tmp_path: Path, monkeypatch: Any) -> None:
    g = drift_org()
    g.fail[("PUT", "/orgs/test-org/teams/iam/repos/test-org/github-access")] = [422]
    r = run("cli", ["apply"], make_repo(tmp_path, BOTH), g, monkeypatch)
    assert r.code == 1
    assert "SKIPPED: Remove `random` from `github-access`" in r.out
    assert not [w for w in r.writes if "/teams/random/repos/test-org/github-access" in w]
    assert g.repos["github-access"].teams["random"] == "push"


def test_the_backup_team_is_never_lowered_on_the_machinery(tmp_path: Path, monkeypatch: Any) -> None:
    g = drift_org()
    g.repos["github-access"].teams["iam"] = "admin"
    g.repos["access-requests"].teams["iam"] = "maintain"
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), g, monkeypatch).out
    assert "`iam`" not in out


NEW_DEMO = edit(
    DEMO, "  demo-admins:\n", "  demo-old:\n    parent: demo\n    permission: read\n    members: []\n  demo-admins:\n"
)
NEW_PILOT = (
    PILOT + "  pilot-x:\n    parent: pilot\n    permission: read\n    repositories: [pilot-api]\n    members: [eve]\n"
)


def test_a_refused_run_does_not_hold_back_the_next(tmp_path: Path, monkeypatch: Any) -> None:
    """demo's `demo-old` is refused (made by hand), so the tag stays. pilot-x, created by that run, is recorded
    at once: the next run does not take it for a hand-made team, and pilot is not frozen by demo."""
    root = make_repo(tmp_path, BOTH, {"teams/demo.yaml": NEW_DEMO, "teams/pilot.yaml": NEW_PILOT}, True)
    g = drift_org()
    g.tags["access-applied"] = git(root, "rev-parse", "HEAD~1")
    g.add_team("demo-old")
    first = run("cli", ["apply"], root, g, monkeypatch)
    assert first.code == 1
    assert "done: Create team `pilot-x` under `pilot`" in first.out
    assert "pilot-x" in g.managed()
    assert "demo-old" not in g.managed()
    assert g.tags["access-applied"] == git(root, "rev-parse", "HEAD~1")
    (root / "teams" / "pilot.yaml").write_text(NEW_PILOT.removesuffix("members: [eve]\n") + "members: [eve, ann]\n")
    git(root, "commit", "-qam", "pilot-x grows")
    second = run("cli", ["apply"], root, g, monkeypatch)
    assert "done: Add @ann to `pilot-x`" in second.out
    refused = [line for line in second.out.splitlines() if line.startswith("REFUSED")]
    assert len(refused) == 1
    assert "`demo-old`" in refused[0]
    assert not any("pilot" in line for line in refused)


def test_a_failed_run_records_the_teams_it_created(tmp_path: Path, monkeypatch: Any) -> None:
    root = make_repo(tmp_path, BOTH, {**BOTH, "teams/pilot.yaml": NEW_PILOT}, True)
    g = drift_org()
    g.tags["access-applied"] = git(root, "rev-parse", "HEAD~1")
    g.fail[("PUT", "/orgs/test-org/teams/pilot-x/memberships/eve")] = [422]
    assert run("cli", ["apply"], root, g, monkeypatch).code == 1
    assert "pilot-x" in g.managed()
    again = run("cli", ["apply"], root, g, monkeypatch)
    assert again.code == 0, again.out
    assert "REFUSED" not in again.out


def test_an_annotated_tag_is_peeled(tmp_path: Path, monkeypatch: Any) -> None:
    root = make_repo(tmp_path, BOTH, {**BOTH, "teams/pilot.yaml": NEW_PILOT}, True)
    g = drift_org()
    g.bootstrapped = False
    g.git_objects["f" * 40] = {"sha": "f" * 40, "object": {"type": "commit", "sha": git(root, "rev-parse", "HEAD~1")}}
    g.tag_objects["access-applied"] = "f" * 40
    (root / "config.yaml").write_text(CONFIG + "adopt_teams: [demo, demo-developers, demo-admins, pilot]\n")
    git(root, "commit", "-qam", "adopt")
    r = run("cli", ["apply"], root, g, monkeypatch)
    assert "REFUSED" not in r.out
    assert "done: Create team `pilot-x` under `pilot`" in r.out


@pytest.mark.parametrize("problem", ["not a commit", "not in the checkout"])
def test_a_bad_tag_stops_apply_with_a_clear_error(tmp_path: Path, monkeypatch: Any, problem: str) -> None:
    root = make_repo(tmp_path, BOTH)
    g = drift_org()
    g.bootstrapped = False
    if problem == "not a commit":
        g.git_objects["f" * 40] = {"sha": "f" * 40, "object": {"type": "tree", "sha": "e" * 40}}
        g.tag_objects["access-applied"] = "f" * 40
        want = "ERROR: The tag `access-applied` must point at a commit, not at tree."
    else:
        g.tags["access-applied"] = "e" * 40
        want = f"ERROR: the tag `access-applied` points at {'e' * 40}, which is not in this checkout of main."
    r = run("cli", ["apply"], root, g, monkeypatch)
    assert r.code == 1
    assert r.out.strip() == want
    assert r.writes == []


@pytest.mark.parametrize(("level", "removed"), [("pull", False), ("push", True)])
def test_a_child_team_listed_with_its_parents_access_is_left_alone(
    tmp_path: Path, monkeypatch: Any, level: str, removed: bool
) -> None:
    """GitHub may list a child team on a repository with the access it inherits from its parent. Removing that
    would change nothing; a child team with more than its parent gives is removed."""
    g = drift_org()
    g.add_team("demo-child", "demo")
    g.repos["demo-infra"].teams["demo-child"] = level
    out = run("cli", ["plan"], make_repo(tmp_path, BOTH), g, monkeypatch).out
    assert ("Remove `demo-child` from `demo-infra`" in out) is removed
