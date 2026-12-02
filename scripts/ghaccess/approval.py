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

from .changes import admins, lost_admin, lowered, membership_only, raised, structural
from .github import GitHubClient, path
from .model import GIT_REF, RANK, Config, Files, access_of, admins_of, files_at, git_output
from .origin import app_made, by_app, login_of, request_of


def trusted_asker(by_app: bool, app_only: bool, requester: str | None) -> str | None:
    """Whose request this is, when that is certain: the author of the request issue, for a pull request only the
    App wrote. Otherwise None: a commit anyone else made can name any author, so who pushed is not known."""
    return requester if by_app and app_only else None


def automatic(
    products: list[str],
    other: list[str],
    before: Files,
    files: Files,
    has_reason: bool,
    gaining: set[str],
    trusted: str | None,
) -> str:
    """Why this change needs no reviewer, or "" when it does. Low risk only:
    - it changes only who is in the teams of existing product files, nothing else in the repository, and
    - nobody's access changes, or someone leaves, or
    - a product admin removes other people (not another admin's Admin: that needs a reviewer), or
    - a product admin adds other people at Write or lower: never themselves, never Maintain or Admin, never
      into an `-admins` team.
    `trusted` is who asked, when that is certain (see `trusted_asker`)."""
    if not products or other or not has_reason:
        return ""
    if not all(p in before and p in files and membership_only(before[p], files[p]) for p in products):
        return ""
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
    pr: dict[str, Any]  # the pull request as read at the start
    moved: bool = False  # the pull request's head is no longer the commit this run was asked to judge


def approval(cfg: Config, files: Files, n: int, base: str, head: str, gh: GitHubClient, root: str) -> Approval:
    """Who may approve PR n at commit `head`, and whether one of them has. `files` are the files at `head`."""
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    pr: dict[str, Any] = gh.get(path("repos", org, repo, "pulls", n))
    target = pr.get("base") or {}
    if target.get("ref") != "main" or str((target.get("repo") or {}).get("full_name") or "").lower() != (
        f"{org}/{repo}".lower()
    ):
        # The status goes on a commit, not a pull request: judging a pull request into another branch could pass
        # the same commit's pull request into main.
        text = f"Pull request #{n} is not into `main` of {org}/{repo}: nothing to judge."
        return Approval(False, text, [], pr, moved=True)
    if pr["head"]["sha"] != head:
        text = f"Pull request #{n} has moved on from {head} to {pr['head']['sha']}: the run for that push judges it."
        return Approval(False, text, [], pr, moved=True)
    before = files_at(root, base)
    # What the commit changes from main, from git (the files API caps its list and is about the pull request,
    # not the commit): every path, a rename as both of its names.
    if not GIT_REF.match(base) or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError(f"not a commit: {base!r}, {head!r}")
    paths = git_output(root, "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}").split("\0")
    paths = [p for p in paths if p]
    products = sorted({p for p in paths if re.fullmatch(r"teams/[^/]+\.yaml", p)})
    other = sorted(p for p in paths if p not in products)

    author = login_of(pr["user"])
    from_app = by_app(cfg, pr)
    number, asked_by = request_of(gh, cfg, pr)
    requester = asked_by or author
    pushers: set[str] = set()  # the accounts named in commits the App did not make: what the commits say
    unknown = False  # a commit the App did not make: who pushed it can't be known, author lines are free text
    commits = gh.paginate(path("repos", org, repo, "pulls", n, "commits"))
    for c in commits:
        if app_made(cfg, c):
            continue
        unknown = True
        for k in ("author", "committer"):
            who = login_of(c.get(k))
            if who and who != "web-flow":
                pushers.add(who)
    trusted = trusted_asker(from_app, not unknown, asked_by)
    gaining = raised(before, files)
    conflicted = {requester} | pushers | gaining

    # Only reviews of the commit judged: an approval of an earlier push does not approve what came after it.
    latest: dict[str, str] = {}
    for rv in gh.paginate(path("repos", org, repo, "pulls", n, "reviews")):
        if rv.get("commit_id") == head and rv["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[login_of(rv.get("user"))] = rv["state"]
    approved = {u for u, s in latest.items() if s == "APPROVED" and u}
    backup_team = cfg.get("backup_team")
    backup = (
        {login_of(m) for m in gh.paginate(path("orgs", org, "teams", backup_team, "members"))} if backup_team else set()
    )

    body = pr.get("body") or ""
    has_reason = (from_app and number is not None and asked_by is not None) or bool(
        re.search(r"^Reason:\s*\S", body, re.M | re.I)
    )

    auto = automatic(products, other, before, files, has_reason, gaining, trusted)
    rows: list[str] = []
    ok, ask = has_reason, set[str]()
    for p in products if not auto else ():
        admins = set(admins_of(before[p])) if p in before else set()
        why = structural(before[p], files[p]) if p in before and p in files else []
        if why:
            admins = set()  # what the product is changes, not only who is in it: the backup team decides
        eligible = (admins - conflicted) or (backup - conflicted)
        who = "admins" if admins - conflicted else "backup team" + (f" ({'; '.join(why)})" if why else "")
        got = sorted(approved & eligible)
        ok = ok and bool(got)
        ask |= set() if got else eligible
        rows.append(
            f"| `{p}` | {who}: {', '.join('@' + e for e in sorted(eligible)) or 'nobody left'} | "
            f"{', '.join('@' + g for g in got) or 'waiting'} |"
        )
    if other:
        eligible = backup - conflicted - {author}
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
    named = f" (the commits name {', '.join('@' + p for p in sorted(pushers))})" if pushers else ""
    pushed = f"unknown, not only the bot{named}: a reviewer must approve" if unknown else "the bot only"
    lines = [
        f"### Independent approval: {'passed' if ok else 'waiting'}",
        "",
        f"- Asked by @{requester}",
        f"- Access goes up for: {', '.join('@' + g for g in sorted(gaining)) or 'nobody'}",
        f"- Pushed by: {pushed}",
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
    return Approval(ok, "\n".join(lines), sorted(ask - {author}), pr)
