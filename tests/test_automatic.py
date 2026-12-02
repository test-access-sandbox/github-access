"""automatic(): which changes are approved without a reviewer. The 16 original cases, and more."""

from __future__ import annotations

import copy
from typing import Any

import pytest
import yaml

from ghaccess.changes import lowered, membership_only, raised
from ghaccess.model import Files

from helpers import DEMO

P = "teams/demo.yaml"
BASE: Files = {
    P: {
        "product": "demo",
        "mode": "additive",
        "infrastructure": ["demo-infra"],
        "people": {"ann": "a@x.io", "bob": "b@x.io", "cat": "c@x.io", "dan": "d@x.io"},
        "teams": {
            "demo": {"permission": "read", "repositories": ["demo-api", "demo-infra"], "members": []},
            "demo-developers": {
                "parent": "demo",
                "permission": "write",
                "repositories": ["demo-api"],
                "members": ["cat"],
            },
            "demo-maintainers": {
                "parent": "demo",
                "permission": "maintain",
                "repositories": ["demo-api", "demo-infra"],
                "members": ["dan"],
            },
            "demo-admins": {
                "parent": "demo",
                "permission": "admin",
                "repositories": ["demo-api", "demo-infra"],
                "members": ["ann", "bob"],
            },
        },
    }
}
BOT = {"user": {"login": "access-bot[bot]", "type": "Bot"}}


def after(**moves: tuple[str | None, str | None]) -> Files:
    """moves: login=(from_team or None, to_team or None)"""
    f = copy.deepcopy(BASE)
    d = f[P]
    for login, (old, new) in moves.items():
        if old:
            d["teams"][old]["members"].remove(login)
        if new:
            d["teams"][new]["members"].append(login)
            d["people"].setdefault(login, f"{login}@x.io")
        if not new and not any(login in t["members"] for t in d["teams"].values()):
            d["people"].pop(login, None)
    return f


def auto(
    files: Files,
    asked_by: str | None,
    pushers: frozenset[str] = frozenset(),
    pr: dict[str, Any] = BOT,
    other: tuple[str, ...] = (),
    before: Files = BASE,
    has_reason: bool = True,
) -> str:
    from ghaccess.approval import automatic, trusted_asker

    by_app = pr["user"].get("type") == "Bot"
    trusted = trusted_asker(by_app, not pushers, asked_by)
    return automatic([P], list(other), before, files, has_reason, raised(before, files), trusted)


# The 16 cases of the original test_auto.py, with the reason each passing case gives.
CASES = [
    ("someone leaves (bot, self)", after(cat=("demo-developers", None)), "cat", {}, "@cat leaves"),
    ("non-admin removes someone else", after(cat=("demo-developers", None)), "dan", {}, ""),
    ("admin removes a developer", after(cat=("demo-developers", None)), "ann", {}, "admin @ann removes @cat"),
    ("admin removes a maintainer", after(dan=("demo-maintainers", None)), "ann", {}, "admin @ann removes @dan"),
    ("admin removes the other admin", after(bob=("demo-admins", None)), "ann", {}, ""),
    ("admin leaves themselves", after(ann=("demo-admins", None)), "ann", {}, "@ann leaves"),
    (
        "admin removes dev, someone else pushed",
        after(cat=("demo-developers", None)),
        "ann",
        {"pushers": frozenset({"eve"})},
        "",
    ),
    (
        "admin adds developer",
        after(eve=(None, "demo-developers")),
        "ann",
        {},
        "admin @ann adds @eve at developer level or lower",
    ),
    ("admin adds read-only", after(eve=(None, "demo")), "ann", {}, "admin @ann adds @eve at developer level or lower"),
    ("admin adds maintainer", after(eve=(None, "demo-maintainers")), "ann", {}, ""),
    (
        "admin adds themselves to devs (no gain)",
        after(ann=(None, "demo-developers")),
        "ann",
        {},
        "nobody's access changes",
    ),
    ("non-admin adds developer", after(eve=(None, "demo-developers")), "cat", {}, ""),
    (
        "admin adds dev + removes dev",
        after(eve=(None, "demo-developers"), cat=("demo-developers", None)),
        "ann",
        {},
        "admin @ann adds @eve at developer level or lower",
    ),
    (
        "admin adds dev + removes other admin",
        after(eve=(None, "demo-developers"), bob=("demo-admins", None)),
        "ann",
        {},
        "",
    ),
    ("developer asks for themselves", after(eve=(None, "demo-developers")), "eve", {}, ""),
    ("other files changed", after(cat=("demo-developers", None)), "cat", {"other": ("README.md",)}, ""),
]


@pytest.mark.parametrize(("name", "files", "asked_by", "kw", "want"), CASES, ids=[c[0] for c in CASES])
def test_original_cases(name: str, files: Files, asked_by: str, kw: dict[str, Any], want: str) -> None:
    assert auto(files, asked_by, **kw) == want


def test_no_reason_needs_a_reviewer() -> None:
    assert auto(after(cat=("demo-developers", None)), "cat", has_reason=False) == ""


def test_no_change_at_all() -> None:
    assert auto(copy.deepcopy(BASE), "dan") == "nobody's access changes"


def test_a_person_s_pull_request_is_never_approved_automatically() -> None:
    """Their commits can name any author, so who pushed is unknown: even an admin's own pull request waits."""
    human = {"user": {"login": "ann", "type": "User"}}
    files = after(eve=(None, "demo-developers"))
    assert auto(files, None, frozenset({"ann"}), human) == ""
    assert auto(files, None, frozenset({"ann", "bob"}), human) == ""


def test_requested_by_line_ignored_on_human_pull_requests() -> None:
    """A person can write any "Requested by" line; only the author counts for their pull requests."""
    human = {"user": {"login": "cat", "type": "User"}}
    assert auto(after(eve=(None, "demo-developers")), "ann", frozenset({"cat"}), human) == ""


def test_bot_pull_request_someone_pushed_to() -> None:
    assert auto(after(eve=(None, "demo-developers")), "ann", frozenset({"ann"})) == ""


def test_admin_cannot_raise_themselves() -> None:
    assert auto(after(ann=(None, "demo-maintainers")), "ann") == "nobody's access changes"  # already Admin
    files = after(eve=(None, "demo-developers"), ann=("demo-admins", "demo-developers"))
    assert auto(files, "ann") == "admin @ann adds @eve at developer level or lower"


def test_new_or_removed_product_file_needs_a_reviewer() -> None:
    from ghaccess.approval import automatic

    assert automatic([P], [], {}, BASE, True, set(), "ann") == ""
    assert automatic([P], [], BASE, {}, True, set(), "ann") == ""


def test_any_other_change_to_the_file_needs_a_reviewer() -> None:
    files = copy.deepcopy(BASE)
    files[P]["teams"]["demo-developers"]["repositories"].append("demo-infra")
    assert not membership_only(BASE[P], files[P])
    assert auto(files, "ann") == ""
    files = copy.deepcopy(BASE)
    files[P]["mode"] = "enforce"
    assert auto(files, "ann") == ""


def test_membership_only_with_expiry_dates() -> None:
    """Outside collaborators carry `expires:` dates; comparing them used to crash (JSON can't hold a date)."""
    d = yaml.safe_load(DEMO)
    e = copy.deepcopy(d)
    e["teams"]["demo-developers"]["members"].append("ann")
    assert membership_only(d, e)
    e["outside_collaborators"][0]["expires"] = yaml.safe_load("2100-01-01")
    assert not membership_only(d, e)


def test_raised_and_lowered() -> None:
    files = after(eve=(None, "demo-maintainers"), cat=("demo-developers", None))
    assert raised(BASE, files) == {"eve"}
    assert lowered(BASE, files) == {"cat"}
    moved = after(dan=("demo-maintainers", "demo-developers"))
    assert lowered(BASE, moved) == {"dan"}
    assert raised(BASE, moved) == set()


def test_new_outside_collaborator_counts_as_raised() -> None:
    files = copy.deepcopy(BASE)
    files[P]["outside_collaborators"] = [{"login": "ext", "repository": "demo-api", "permission": "read"}]
    assert raised(BASE, files) == {"ext"}


def test_joining_admins_counts_as_more_access() -> None:
    """The reviewer's probe: bob reads already; joining an `-admins` that grants nothing more is still more access."""
    from ghaccess.changes import lowered

    base = copy.deepcopy(BASE)
    base[P]["people"]["eve"] = "e@x.io"
    base[P]["teams"]["demo"]["members"].append("eve")
    base[P]["teams"]["demo-admins"]["permission"] = "read"  # as the probe had it; check refuses this now
    base[P]["teams"]["demo-admins"]["repositories"] = []
    joined = copy.deepcopy(base)
    joined[P]["teams"]["demo-admins"]["members"].append("eve")
    assert raised(base, joined) == {"eve"}
    assert lowered(joined, base) == {"eve"}
    assert auto(joined, "eve", before=base) == ""
    assert auto(joined, "ann", before=base) == ""  # an admin adding an admin is never automatic
