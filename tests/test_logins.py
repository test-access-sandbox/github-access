"""GitHub logins ignore case: `Ann` and `ann` are one person everywhere."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ghaccess.changes import raised
from ghaccess.model import normalize
from ghaccess.plan import diff
from ghaccess.rules import check
from ghaccess.state import OrgState, TeamState

from helpers import CONFIG, DEMO, drift_org, edit, make_repo, run

CFG = yaml.safe_load(CONFIG)


def files(text: str) -> dict[str, Any]:
    return {"teams/demo.yaml": yaml.safe_load(text)}


def test_two_spellings_of_one_login_are_rejected() -> None:
    text = edit(DEMO, "people:\n", "people:\n  ANN: ann@example.com\n")
    text = edit(text, "    members: [cat, ghost]", "    members: [cat, ghost, ANN]")
    assert (
        "teams/demo.yaml: someone is under people twice, spelled with different capitals: GitHub logins ignore case"
        in check(CFG, files(text))
    )


def test_a_member_listed_twice_with_other_capitals() -> None:
    text = edit(DEMO, "    members: [cat, ghost]", "    members: [cat, ghost, Cat]")
    assert "teams/demo.yaml: team demo-developers: someone is listed twice" in check(CFG, files(text))


def test_capitals_in_the_file_match_people_in_any_case() -> None:
    text = edit(DEMO, "    members: [cat, ghost]", "    members: [CAT, ghost]")
    assert check(CFG, files(text)) == []


def test_normalize_lowers_every_login() -> None:
    text = edit(DEMO, "  ann: ann@example.com", "  Ann: ann@example.com")
    text = edit(text, "    members: [ann, bob]", "    members: [Ann, bob]")
    text = edit(text, "  - login: bob-ext", "  - login: Bob-Ext")
    d = normalize(files(text))["teams/demo.yaml"]
    assert "ann" in d["people"]
    assert d["teams"]["demo-admins"]["members"] == ["ann", "bob"]
    assert d["outside_collaborators"][0]["login"] == "bob-ext"


def test_an_admin_adding_themselves_in_capitals_still_gains_access() -> None:
    """The reviewer's probe: `ann` adds `ANN` to developers. Normalized, nobody new joins, and check refuses it."""
    before = normalize(files(DEMO))
    text = edit(DEMO, "people:\n", "people:\n  ANN: x@example.com\n")
    text = edit(text, "    members: [cat, ghost]", "    members: [cat, ghost, ANN]")
    assert check(CFG, files(text))  # refused as written
    assert raised(before, normalize(files(text))) == set()  # and ann has Admin already, which Write is not above


def test_plan_does_not_flap_on_capitals() -> None:
    """A file with `Eve` and GitHub with `eve`: nothing to add or remove."""
    f = normalize(files(edit(edit(DEMO, "  cat: cat@example.com", "  Cat: cat@example.com"), "[cat, ghost]", "[Cat]")))
    now = OrgState(
        members={"ann", "bob", "cat", "dan"},
        teams={
            "demo": TeamState(1, None, {}),
            "demo-developers": TeamState(2, "demo", {"cat": "MEMBER"}),
            "demo-maintainers": TeamState(3, "demo", {"dan": "MEMBER"}),
            "demo-admins": TeamState(4, "demo", {"ann": "MEMBER", "bob": "MEMBER"}),
            "everyone": TeamState(5, None, {"ann": "MEMBER", "bob": "MEMBER", "cat": "MEMBER", "dan": "MEMBER"}),
        },
    )
    steps = [s.description for s in diff(CFG, f, now).steps]
    assert not any("cat" in s.lower() for s in steps), steps


def test_api_logins_are_lowered(tmp_path: Path, monkeypatch: Any) -> None:
    g = drift_org()
    g.teams["demo-developers"].members = {"CAT": "MEMBER"}
    r = run("cli", ["plan"], make_repo(tmp_path, {"teams/demo.yaml": DEMO}), g, monkeypatch)
    assert "Add @cat to `demo-developers`" not in r.out
    assert "CAT" not in r.out
