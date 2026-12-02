"""How access changes between two versions of the product files. Pure functions, no GitHub calls."""

from __future__ import annotations

import copy
from typing import Any

from .model import LEVEL, RANK, Files, ProductFile, access_of, admins_of


def raised(before: Files, after: Files) -> set[str]:
    """Logins whose access goes up from `before` to `after`: a new repository, a higher level, a new outside grant."""
    logins: set[str] = set()
    for d in after.values():
        logins |= set(d.get("people") or {})
    out = {
        login
        for login in logins
        if any(
            RANK[lvl] > RANK.get(access_of(before, login).get(r, ""), -1) for r, lvl in access_of(after, login).items()
        )
    }

    def grants(files: Files) -> dict[tuple[str, str], str]:
        return {
            (oc["repository"], oc["login"]): LEVEL[oc["permission"]]
            for d in files.values()
            for oc in d.get("outside_collaborators") or []
        }

    b = grants(before)
    out |= {login for (r, login), lvl in grants(after).items() if RANK[lvl] > RANK.get(b.get((r, login), ""), -1)}
    return out | {login for _, login in admins(after) - admins(before)}


def lowered(before: Files, after: Files) -> set[str]:
    """Logins whose access goes down from `before` to `after`: a repository lost or a lower level."""
    logins: set[str] = set()
    for d in before.values():
        logins |= set(d.get("people") or {})
        for t in (d.get("teams") or {}).values():
            logins |= set(t.get("members") or [])
    return {
        login
        for login in logins
        if any(
            RANK[lvl] > RANK.get(access_of(after, login).get(r, ""), -1) for r, lvl in access_of(before, login).items()
        )
    } | {login for _, login in admins(before) - admins(after)}


def admins(files: Files) -> set[tuple[str, str]]:
    """(product, login) for everyone in a product's `-admins` team.

    Joining one is more access (they approve the file) even when no repository level changes; leaving is less.
    """
    return {(str(d.get("product")), m) for d in files.values() for m in admins_of(d)}


def lost_admin(before: Files, after: Files, login: str) -> bool:
    """True when `login` has Admin on a repository before and not after."""
    now = access_of(after, login)
    return any(lvl == "admin" and now.get(r) != "admin" for r, lvl in access_of(before, login).items())


def membership_only(a: ProductFile, b: ProductFile) -> bool:
    """True when two versions of a product file differ only in who is in the teams (members and people)."""

    def strip(d: ProductFile) -> Any:
        d = copy.deepcopy(d)  # not a JSON round trip: YAML gives dates (expires:), which JSON can't hold
        d.pop("people", None)
        for t in (d.get("teams") or {}).values():
            t.pop("members", None)
        return d

    return bool(strip(a) == strip(b))


def repos_of(d: ProductFile) -> set[str]:
    """Every repository a product file reaches: its teams' and its outside collaborators'."""
    out = {str(r) for t in (d.get("teams") or {}).values() for r in (t or {}).get("repositories") or []}
    return out | {str(oc["repository"]) for oc in d.get("outside_collaborators") or [] if oc.get("repository")}


def structural(a: ProductFile, b: ProductFile) -> list[str]:
    """The changes from `a` to `b` that only the backup team approves: they change what the product is, not who
    is in it. A repository added to the product, a new team, or a team moved under another parent."""
    out: list[str] = []
    ta, tb = a.get("teams") or {}, b.get("teams") or {}
    out += [f"new team `{t}`" for t in sorted(set(tb) - set(ta))]
    out += [
        f"`{t}` moves under `{(tb[t] or {}).get('parent')}`"
        for t in sorted(set(ta) & set(tb))
        if (ta[t] or {}).get("parent") != (tb[t] or {}).get("parent")
    ]
    out += [f"new repository `{r}`" for r in sorted(repos_of(b) - repos_of(a))]
    return out
