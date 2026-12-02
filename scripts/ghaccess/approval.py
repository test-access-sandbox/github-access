"""Who must approve a pull request on the access repository, and whether they have.

The product's admins approve (`<product>-admins`, as the file is on main), never the person who asked,
anyone who pushed to the pull request, or anyone whose access goes up. When no admin is left, the backup
team approves. Changes outside teams/ always need the backup team. Low-risk membership changes are
approved automatically (`automatic`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .changes import admins, lost_admin, lowered, membership_only, raised
from .github import GitHubClient, path
from .model import RANK, Config, Files, access_of, admins_of, files_at
from .notify import request_of


def automatic(
    products: list[str],
    other: list[str],
    before: Files,
    files: Files,
    has_reason: bool,
    gaining: set[str],
    pr: dict[str, Any],
    asked_by: str | None,
    pushers: set[str],
) -> str:
    """Why this change needs no reviewer, or "" when it does. Low risk only:
    - it changes only who is in the teams of existing product files, nothing else in the repository, and
    - nobody's access changes, or someone leaves, or
    - a product admin removes other people (not another admin's Admin: that needs a reviewer), or
    - a product admin adds other people at Write or lower: never themselves, never Maintain or Admin.
    Who asked is trusted only when nobody else pushed: the author of a person's pull request, or the
    "Requested by" line of a pull request only the bot has touched."""
    if not products or other or not has_reason:
        return ""
    if not all(p in before and p in files and membership_only(before[p], files[p]) for p in products):
        return ""
    author = pr["user"]["login"].lower()
    by_bot = pr["user"].get("type") == "Bot" or author.endswith("[bot]")
    trusted = (asked_by if by_bot and not pushers else None) if by_bot else (author if pushers <= {author} else None)
    is_admin = bool(trusted) and all(trusted in admins_of(before[p]) for p in products)
    if not gaining:
        losing = lowered(before, files)
        if not losing:
            return "nobody's access changes"
        if trusted and losing == {trusted}:
            return f"@{trusted} leaves"
        # An admin may remove others, but not take another admin's Admin away: that needs iam.
        if is_admin and not any(lost_admin(before, files, login) for login in losing - {trusted}):
            return f"admin @{trusted} removes {', '.join('@' + login for login in sorted(losing))}"
        return ""
    if not trusted or trusted in gaining or not is_admin:
        return ""
    if any(lost_admin(before, files, login) for login in lowered(before, files) - {trusted}):
        return ""
    if admins(files) - admins(before):  # a new admin approves the file from now on: never automatic
        return ""
    for g in gaining:
        was = access_of(before, g)
        if any(
            RANK[lvl] > RANK["push"]
            for r, lvl in access_of(files, g).items()
            if RANK[lvl] > RANK.get(was.get(r, ""), -1)
        ):
            return ""
    return f"admin @{trusted} adds {', '.join('@' + g for g in sorted(gaining))} at developer level or lower"


@dataclass
class Approval:
    ok: bool
    text: str  # the markdown posted on the pull request
    ask: list[str]  # who to request a review from
    pr: dict[str, Any]  # the pull request as read at the start, so the status goes on the commit judged


def approval(cfg: Config, files: Files, n: int, base: str, gh: GitHubClient, root: str) -> Approval:
    """Who may approve PR n, and whether one of them has."""
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    pr: dict[str, Any] = gh.get(path("repos", org, repo, "pulls", n))
    before = files_at(root, base)
    paths = [f["filename"] for f in gh.paginate(path("repos", org, repo, "pulls", n, "files"))]
    products = sorted({p for p in paths if re.fullmatch(r"teams/[^/]+\.yaml", p)})
    other = sorted(p for p in paths if p not in products)

    _, asked_by = request_of(cfg, pr)
    asked_by = asked_by.lower() if asked_by else None
    requester = (asked_by or pr["user"]["login"]).lower()
    pushers: set[str] = set()
    for c in gh.paginate(path("repos", org, repo, "pulls", n, "commits")):
        for k in ("author", "committer"):
            if c.get(k) and c[k].get("type") != "Bot" and c[k]["login"] != "web-flow":
                pushers.add(c[k]["login"].lower())
    gaining = raised(before, files)
    conflicted = {requester} | pushers | gaining

    latest: dict[str, str] = {}
    for rv in gh.paginate(path("repos", org, repo, "pulls", n, "reviews")):
        if rv["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[rv["user"]["login"].lower()] = rv["state"]
    approved = {u for u, s in latest.items() if s == "APPROVED"}
    backup_team = cfg.get("backup_team")
    backup = (
        {m["login"].lower() for m in gh.paginate(path("orgs", org, "teams", backup_team, "members"))}
        if backup_team
        else set()
    )

    body = pr.get("body") or ""
    has_reason = bool(asked_by) or bool(re.search(r"^Reason:\s*\S", body, re.M | re.I))

    auto = automatic(products, other, before, files, has_reason, gaining, pr, asked_by, pushers)

    rows: list[str] = []
    ok, ask = has_reason, set[str]()
    for p in products if not auto else ():
        admins = set(admins_of(before[p])) if p in before else set()
        eligible = (admins - conflicted) or (backup - conflicted)
        who = "admins" if admins - conflicted else "backup team"
        got = sorted(approved & eligible)
        ok = ok and bool(got)
        ask |= set() if got else eligible
        rows.append(
            f"| `{p}` | {who}: {', '.join('@' + e for e in sorted(eligible)) or 'nobody left'} | "
            f"{', '.join('@' + g for g in got) or 'waiting'} |"
        )
    if other:
        eligible = backup - conflicted - {pr["user"]["login"].lower()}
        got = sorted(approved & eligible)
        ok = ok and bool(got)
        ask |= set() if got else eligible
        rows.append(
            f"| {', '.join(f'`{p}`' for p in other)} | backup team: "
            f"{', '.join('@' + e for e in sorted(eligible)) or 'nobody left'} | "
            f"{', '.join('@' + g for g in got) or 'waiting'} |"
        )

    if auto:
        ok = True
        rows.append(f"| {', '.join(f'`{p}`' for p in products)} | nobody needed: {auto} | approved automatically |")

    blocked = sorted(approved & conflicted)
    lines = [
        f"### Independent approval: {'passed' if ok else 'waiting'}",
        "",
        f"- Asked by @{requester}",
        f"- Access goes up for: {', '.join('@' + g for g in sorted(gaining)) or 'nobody'}",
        f"- Pushed by: {', '.join('@' + p for p in sorted(pushers)) or 'the bot only'}",
        "",
        "| Changed | Who may approve | Approved by |",
        "| --- | --- | --- |",
        *rows,
    ]
    if not has_reason:
        lines += ["", "Add a line `Reason: <why>` to the pull request description."]
    if blocked:
        lines += [
            "",
            f"Not counted: {', '.join('@' + b for b in blocked)} asked for, pushed to, or gains access "
            f"from this change, so cannot approve it.",
        ]
    return Approval(ok, "\n".join(lines), sorted(ask - {pr["user"]["login"].lower()}), pr)
