"""The command line: commands, arguments and exit codes, and the snapshot and restore scripts."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from fake_github import FakeGitHub
from helpers import BAD, BOTH, PILOT, drift_org, git, make_repo, run

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def test_check_passes(tmp_path: Path, monkeypatch: Any) -> None:
    r = run("cli", ["check"], make_repo(tmp_path, BOTH), FakeGitHub(), monkeypatch)
    assert (r.code, r.out) == (0, "All 2 product files follow the rules.\n")
    assert FakeGitHub().calls == []


def test_check_needs_no_token(tmp_path: Path, monkeypatch: Any) -> None:
    root = make_repo(tmp_path, BOTH)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    from ghaccess.cli import main

    assert main(["check"], root=str(root)) == 0


def test_other_commands_refuse_broken_files(tmp_path: Path, monkeypatch: Any) -> None:
    g = FakeGitHub()
    r = run("cli", ["plan"], make_repo(tmp_path, {**BOTH, "teams/bad.yaml": BAD}), g, monkeypatch)
    assert r.code == "Fix the files first:\n" + "\n".join(
        line
        for line in (Path(__file__).parent / "golden" / "check_broken.txt").read_text().splitlines()[1:]
        if "misnamed" not in line
    )
    assert g.calls == []


def test_token_is_required(tmp_path: Path, monkeypatch: Any) -> None:
    r = run("cli", ["plan"], make_repo(tmp_path, BOTH), FakeGitHub(), monkeypatch, env={"GH_TOKEN": ""})
    assert isinstance(r.code, str)
    assert r.code.startswith("GH_TOKEN is not set")


def test_unknown_command(tmp_path: Path, monkeypatch: Any) -> None:
    assert run("cli", ["nope"], make_repo(tmp_path, BOTH), FakeGitHub(), monkeypatch).code == 2


def test_script_runs_as_the_workflows_call_it(tmp_path: Path) -> None:
    """`python scripts/access.py check`, from a copy of the repository: no install, no PYTHONPATH."""
    import shutil

    root = make_repo(tmp_path / "repo", BOTH)
    shutil.copytree(SCRIPTS, root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    out = subprocess.run([sys.executable, "scripts/access.py", "check"], cwd=root, capture_output=True, text=True)
    assert (out.returncode, out.stdout) == (0, "All 2 product files follow the rules.\n"), out.stderr


def test_snapshot_and_restore(tmp_path: Path, monkeypatch: Any) -> None:
    g, root = drift_org(), make_repo(tmp_path / "repo", BOTH)
    out_dir = tmp_path / "snaps"
    r = run("snapshot", ["demo", "--out", str(out_dir)], root, g, monkeypatch)
    assert r.code == 0
    (snap_path,) = out_dir.iterdir()
    assert r.out == f"{snap_path}: 3 repositories, 5 teams, 2 direct grants\n"
    snap = json.loads(snap_path.read_text())
    assert snap["repositories"]["demo-api"]["direct"] == {
        "alice": {"outside": False, "role": "write"},
        "bob-ext": {"outside": True, "role": "read"},
    }
    assert snap["teams"]["demo"] == ["ann", "bob", "zed"]  # REST team members include child teams
    assert r.writes == []

    g.repos["demo-api"].teams.pop("old-team")
    g.repos["demo-api"].direct.pop("alice")
    g.teams.pop("legacy-keep")
    dry = run("restore", [str(snap_path)], root, g, monkeypatch)
    assert dry.out.splitlines()[1:] == [
        "- Give `old-team` Write on `demo-api`",
        "- Give @alice write on `demo-api` directly",
        "! Team `legacy-keep` no longer exists, so its Read on `demo-api` is not restored. Its members were: none.",
        "",
        "Run again with --execute to restore.",
    ]
    assert dry.writes == []
    refused = run("restore", [str(snap_path), "--execute"], root, g, monkeypatch)
    assert isinstance(refused.code, str)
    assert "is in mode: enforce" in refused.code
    forced = run("restore", [str(snap_path), "--execute", "--force"], root, g, monkeypatch)
    assert forced.code == 0
    assert forced.writes == [
        'PUT /orgs/test-org/teams/old-team/repos/test-org/demo-api {"permission": "push"} [app-token]',
        'PUT /repos/test-org/demo-api/collaborators/alice {"permission": "push"} [app-token]',
    ]


def test_snapshot_unknown_product(tmp_path: Path, monkeypatch: Any) -> None:
    r = run("snapshot", ["nope"], make_repo(tmp_path, BOTH), FakeGitHub(), monkeypatch)
    assert r.code == "No product file for `nope`. Products: demo, pilot"


def test_restore_refuses_another_org(tmp_path: Path, monkeypatch: Any) -> None:
    snap = tmp_path / "s.json"
    snap.write_text(
        json.dumps({"org": "elsewhere", "product": "demo", "taken_at": "T", "repositories": {}, "teams": {}})
    )
    r = run("restore", [str(snap)], make_repo(tmp_path / "repo", BOTH), FakeGitHub(), monkeypatch)
    assert r.code == "The snapshot is of elsewhere, this config is for test-org."


def test_a_symbolic_link_under_teams_is_refused(tmp_path: Path, monkeypatch: Any) -> None:
    """A product file pointing elsewhere on the runner is never read."""
    root = make_repo(tmp_path / "repo", BOTH)
    secret = tmp_path / "secret.yaml"
    secret.write_text("product: x\n")
    (root / "teams" / "x.yaml").symlink_to(secret)
    r = run("cli", ["check"], root, FakeGitHub(), monkeypatch)
    assert r.code == 1
    assert (
        r.out
        == "The files break these rules:\n- teams/x.yaml is a symbolic link: product files and config.yaml must be plain files\n"
    )


def test_a_symbolic_link_in_the_commit_judged_is_refused(tmp_path: Path, monkeypatch: Any) -> None:
    from helpers import git

    root = make_repo(tmp_path / "repo", BOTH)
    (root / "teams" / "x.yaml").symlink_to("/etc/hostname")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "link")
    head = git(root, "rev-parse", "HEAD")
    (root / "teams" / "x.yaml").unlink()  # the working tree is clean; the commit is not
    r = run("cli", ["approval", "1", "HEAD~1", head], root, FakeGitHub(), monkeypatch)
    assert r.code == 1
    assert "teams/x.yaml at " in r.out
    assert "is not a plain file (git mode 120000)" in r.out


def test_old_python_is_refused_at_startup(tmp_path: Path) -> None:
    """The entry points say which Python they need instead of failing on syntax they don't know."""
    script = Path(__file__).parent.parent / "scripts" / "access.py"
    shim = tmp_path / "run.py"
    shim.write_text(f"import sys\nsys.version_info = (3, 9, 0)\nexec(open({str(script)!r}).read())\n")
    r = subprocess.run([sys.executable, str(shim), "check"], capture_output=True, text=True)
    assert r.returncode == 1
    assert r.stderr.strip() == "Python 3.10 or later is needed; this is 3.9."


def test_pr_files_reads_blobs_so_no_attribute_or_filter_applies(tmp_path: Path, monkeypatch: Any) -> None:
    """A .gitattributes naming a filter whose command is configured on the machine never runs: the files are
    read as blobs. Anything that is not teams/<product>.yaml stops it."""
    root = make_repo(tmp_path, BOTH, {**BOTH, "teams/pilot.yaml": PILOT + "# from the pull request\n"}, True)
    head = git(root, "rev-parse", "HEAD")
    (root / "teams" / ".gitattributes").write_text("*.yaml filter=evil\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "a pull request adds attributes")
    bad = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "HEAD~2")
    (root / "teams" / ".gitattributes").write_text("*.yaml filter=evil\n")  # in the worktree too
    marker = tmp_path / "ran"
    git(root, "config", "filter.evil.smudge", f"touch {marker}; cat")
    git(root, "config", "filter.evil.clean", f"touch {marker}; cat")

    r = run("cli", ["pr-files", head], root, FakeGitHub(), monkeypatch)
    assert r.code == 0, r.out
    assert (root / "teams" / "pilot.yaml").read_text().endswith("# from the pull request\n")
    assert sorted(p.name for p in (root / "teams").iterdir()) == ["demo.yaml", "pilot.yaml"]
    r = run("cli", ["pr-files", bad], root, FakeGitHub(), monkeypatch)
    assert r.code == 1
    assert "teams/.gitattributes (100644 blob): only product files" in r.out
    assert not marker.exists()


def test_pr_files_refuses_a_symbolic_link(tmp_path: Path, monkeypatch: Any) -> None:
    root = make_repo(tmp_path, BOTH)
    (root / "teams" / "evil.yaml").symlink_to("/etc/passwd")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "link")
    r = run("cli", ["pr-files", git(root, "rev-parse", "HEAD")], root, FakeGitHub(), monkeypatch)
    assert r.code == 1
    assert "teams/evil.yaml (120000 blob)" in r.out
