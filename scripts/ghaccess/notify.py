"""Telling the requester: the comments on request issues after apply, or when a pull request is declined."""

from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from typing import Any

from .changes import lowered, raised, repos_of
from .github import GitHubClient, path
from .model import PLAN_MARK, WORD, Config, Files, access_of, admins_of, files_at, mode_of
from .origin import confirmed, login_of, request_number, request_of
from .plan import Blocker


def no_mentions(text: str) -> str:
    """Someone's own words, quoted: an `@name` in them must not notify anyone. A zero-width space after each `@`
    keeps the text readable and the mention inert."""
    return text.replace("@", "@\u200b")


def tell(
    gh: GitHubClient,
    cfg: Config,
    number: int,
    text: str,
    close_as: str | None = None,
    label: str | None = None,
) -> None:
    """Comment on a request issue, unless the same marked comment is there already (a run that failed after
    commenting); then label it and optionally close it."""
    base = path("repos", cfg["org"], cfg["request_repo"], "issues", number)
    first = text.split("\n", 1)[0]
    already = first.startswith("<!-- access-notify ") and any(
        (c.get("body") or "").startswith(first) for c in gh.paginate(f"{base}/comments")
    )
    if not already:
        gh.request("POST", f"{base}/comments", {"body": text})
    if label:
        gh.request("PUT", f"{base}/labels", {"labels": ["access-request", label]})
    if close_as:
        gh.request("PATCH", base, {"state": "closed", "state_reason": close_as})


def applied_message(files: Files, before: Files | None, login: str | None, html_url: str) -> str:
    """The comment for a request once apply has made the change. `before` is None when git can't tell."""
    if before is not None:
        changed = sorted(raised(before, files) | lowered(before, files))
        # Additive products hold removals: the file changes, GitHub keeps the old access.
        kept: dict[str, list[str]] = {}
        for p, d in before.items():
            if mode_of(files.get(p, d)) != "additive":
                continue
            for gone in lowered({p: d}, {p: files.get(p, {"teams": {}})}):
                kept.setdefault(d.get("product", p), []).append(gone)
    else:
        changed, kept = ([login] if login else []), {}

    if changed and changed != [login]:  # someone asked for other people: one line each
        lines = []
        for c in changed:
            got = access_of(files, c)
            by_level: dict[str, list[str]] = {}
            for r, lvl in sorted(got.items()):
                by_level.setdefault(WORD[lvl], []).append(f"`{r}`")
            held_in = [p for p, ls in kept.items() if c in ls]
            if got:
                now = "; ".join(f"{w} on {', '.join(rs)}" for w, rs in by_level.items())
            elif held_in:
                now = (
                    f"removed from {', '.join(f'`{p}`' for p in held_in)} in the file; keeps their current "
                    f"GitHub access until it moves to enforce (additive mode)"
                )
            else:
                now = "no access through any product team"
            lines.append(f"- @{c}: {now}")
        text = "Done. Access now, through their teams:\n\n" + "\n".join(lines) + f"\n\nApproved in {html_url}."
    elif got := access_of(files, login) if login else {}:
        rows = "\n".join(f"| `{r}` | {WORD[lvl]} |" for r, lvl in sorted(got.items()))
        text = (
            f"Done. @{login}'s access now, through their teams:\n\n| Repository | Access |\n| --- | --- |\n{rows}\n\n"
            f"Approved in {html_url}."
        )
    elif any(login in ls for ls in kept.values()):
        text = (
            f"Done. @{login} is removed in the file, but keeps their current GitHub access until "
            f"{', '.join(f'`{p}`' for p, ls in kept.items() if login in ls)} moves to enforce (additive mode). "
            f"Approved in {html_url}."
        )
        kept = {}
    else:
        text = f"Done. @{login} no longer has access through any product team. Approved in {html_url}."
    if kept and not (changed and changed != [login]):
        text += "\n\n" + "\n".join(
            f"`{p}` is in additive mode, so removals are held: {', '.join('@' + x for x in sorted(ls))} "
            f"{'keeps' if len(ls) == 1 else 'keep'} their current access in GitHub until `{p}` moves to enforce."
            for p, ls in sorted(kept.items())
        )
    return text


MAX_PAGES = 10  # closed pull requests read per run, 100 a page: back to the last applied commit, at most 1000


def notify_applied(
    gh: GitHubClient,
    cfg: Config,
    root: str,
    held_products: set[str],
    since: str | None = None,
    blockers: list[Blocker] | tuple[Blocker, ...] = (),
) -> None:
    """After apply: tell every request whose pull request is merged into the commit applied (HEAD) and that is
    still open. Merges are never missed: a run that was skipped or cancelled is caught up by the next one.

    - Applying failed or was refused for a product the request changed (`held_products`): told once (label
      `apply-failed`); the request stays open, and the run that succeeds tells them it is done.
    - A note stands in the way of the request's own change (`blockers`: a person not in the org, a repository
      that does not exist): told what is missing, once (label `apply-incomplete`); the request stays open.
    - Otherwise: done, and the request is closed.

    Each comment carries a marker, so a run that fails after commenting never comments twice.
    `since` is the commit applied in full before: pull requests are read back to it (MAX_PAGES at most).
    """
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    waiting: dict[int, dict[str, Any]] = {
        i["number"]: i
        for i in gh.paginate(path("repos", org, cfg["request_repo"], "issues") + "?state=open&labels=access-request")
        if not i.get("pull_request")
    }
    after = _committed(root, since)
    # A request told of a failure or of something missing waits for a later run to tell it is done: read back
    # past the last applied commit for it.
    stuck = any(
        {x.get("name") for x in i.get("labels") or []} & {"apply-failed", "apply-incomplete"} for i in waiting.values()
    )
    pulls = path("repos", org, repo, "pulls") + "?state=closed&sort=updated&direction=desc&per_page=100"
    for page in range(1, MAX_PAGES + 1):
        if not waiting:
            return
        prs = gh.get(f"{pulls}&page={page}") or []
        for pr in prs:
            number = request_number(cfg, pr)
            merge = str(pr.get("merge_commit_sha") or "")
            if number not in waiting or not pr.get("merged_at") or not SHA.match(merge) or not _applied(root, merge):
                continue
            if not confirmed(gh, cfg, number, pr):
                continue
            _tell_merged(gh, cfg, root, waiting.pop(number), pr, merge, held_products, blockers)
        # Sorted by last update: every pull request merged after `since` was updated after it too.
        older = after is not None and _when(str(prs[-1].get("updated_at") or "")) < after if prs else False
        if len(prs) < 100 or (older and not stuck):
            return  # the last page, or a page older than the last applied commit


def _tell_merged(
    gh: GitHubClient,
    cfg: Config,
    root: str,
    issue: dict[str, Any],
    pr: dict[str, Any],
    merge: str,
    held_products: set[str],
    blockers: list[Blocker] | tuple[Blocker, ...],
) -> None:
    number = issue["number"]
    login = login_of(issue.get("user")) or None
    labels = {x.get("name") for x in issue.get("labels") or []}
    files = files_at(root, merge)
    try:
        before: Files | None = files_at(root, f"{merge}^1")
    except subprocess.CalledProcessError:
        before = None
    old = before or {}
    changed = {str(d.get("product")) for p, d in {**old, **files}.items() if old.get(p) != files.get(p)}
    if changed & held_products:
        if "apply-failed" not in labels:
            text = f"Approved in {pr['html_url']}, but applying it failed. DevSecOps has been told."
            tell(gh, cfg, number, mark(pr, "failed", text), label="apply-failed")
        return
    people = (raised(old, files) | lowered(old, files)) if before is not None else {login or ""}
    reached = {r for p in people for r in access_of(files, p)}
    for p, d in files.items():
        if old.get(p) != d:
            reached |= repos_of(d) - (repos_of(old[p]) if p in old else set())
    missing = [b.note for b in blockers if (b.login and b.login in people) or (b.repo and b.repo in reached)]
    if missing:
        if "apply-incomplete" not in labels:
            text = (
                f"Approved in {pr['html_url']}, but not all of it could be applied yet:\n\n"
                + "\n".join(f"- {m}" for m in missing)
                + "\n\nThis request stays open: I'll comment here when it is done."
            )
            tell(gh, cfg, number, mark(pr, "incomplete", text), label="apply-incomplete")
        return
    text = mark(pr, "done", applied_message(files, before, login, pr["html_url"]))
    tell(gh, cfg, number, text, close_as="completed", label="done")


def mark(pr: dict[str, Any], kind: str, text: str) -> str:
    """`text` with a hidden marker naming the pull request and the outcome, so it is never posted twice."""
    return f"<!-- access-notify {pr.get('number')} {kind} -->\n{text}"


SHA = re.compile(r"^[0-9a-f]{40}$")


def _applied(root: str, sha: str) -> bool:
    """True when commit `sha` is part of HEAD, the commit just applied."""
    r = subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", sha, "HEAD"], capture_output=True)
    return r.returncode == 0


def _when(stamp: str) -> datetime:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return datetime.max.replace(tzinfo=timezone.utc)  # unknown: not older


def _committed(root: str, sha: str | None) -> datetime | None:
    """When commit `sha` was made (merged, for a merge commit); None when there is no such commit."""
    if not sha or not SHA.match(sha):
        return None
    r = subprocess.run(["git", "-C", root, "log", "-1", "--format=%cI", sha], capture_output=True, text=True)
    return _when(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None


def declined(gh: GitHubClient, cfg: Config, files: Files, n: int) -> None:
    """PR n was closed unmerged: quote the latest comment from someone who could have approved it, and close the
    request. Only the product's admins (as the files are on main) and the backup team are quoted: anyone else's
    words would read as the decision."""
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    pr = gh.get(path("repos", org, repo, "pulls", n))
    if pr.get("merged_at"):
        return
    number, requester = request_of(gh, cfg, pr)
    if not number:
        return
    changed = {f["filename"] for f in gh.paginate(path("repos", org, repo, "pulls", n, "files"))}
    deciders = {m for p in changed if p in files for m in admins_of(files[p])}
    if cfg.get("backup_team"):
        deciders |= {login_of(m) for m in gh.paginate(path("orgs", org, "teams", cfg["backup_team"], "members"))}
    # Only someone who may decide, or the requester withdrawing, closes a request. Anyone else who can close pull
    # requests here (Triage) is told so, the pull request is reopened, and the request stays open.
    closer = login_of((gh.get(path("repos", org, repo, "issues", n)) or {}).get("closed_by"))
    if not closer or closer not in deciders | {requester}:
        reopened = gh.request("PATCH", path("repos", org, repo, "pulls", n), {"state": "open"}, ok=(422,))
        again = "I reopened it." if reopened.status != 422 else "It could not be reopened: open a new request."
        gh.request(
            "POST",
            path("repos", org, repo, "issues", n, "comments"),
            {
                "body": f"Closed by @{closer or 'an unknown account'}, who can't decide this request: only the "
                f"product's admins, the `{cfg.get('backup_team')}` team or the requester can. {again}"
            },
        )
        return
    # Comments have created_at; reviews have submitted_at instead.
    said = [
        (c.get("created_at") or c.get("submitted_at") or "", login_of(c.get("user")), c.get("body") or "")
        for c in gh.paginate(path("repos", org, repo, "issues", n, "comments"))
        + gh.paginate(path("repos", org, repo, "pulls", n, "reviews"))
        if login_of(c.get("user")) in deciders
        and (c.get("body") or "").strip()
        and PLAN_MARK not in (c.get("body") or "")
    ]
    if said:
        _, who, text = max(said)
        reason = "\n".join("> " + line for line in no_mentions(text).strip().splitlines())
        msg = f"Declined by @{who} in {pr['html_url']}:\n\n{reason}"
    else:
        msg = f"Declined in {pr['html_url']} with no reason given. Ask the product's admins, or open a new request."
    tell(gh, cfg, number, msg, close_as="not_planned", label="declined")
