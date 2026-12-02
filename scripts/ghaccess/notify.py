"""Telling the requester: the comments on request issues after apply, or when a pull request is declined."""

from __future__ import annotations

import re
import subprocess
from typing import Any

from .changes import lowered, raised
from .github import GitHubClient, path
from .model import PLAN_MARK, WORD, Config, Files, access_of, admins_of, files_at, mode_of
from .origin import login_of, request_number, request_of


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
    """Comment on a request issue; optionally label it and close it."""
    base = path("repos", cfg["org"], cfg["request_repo"], "issues", number)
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


def notify_applied(gh: GitHubClient, cfg: Config, root: str, failed_products: set[str]) -> None:
    """After apply: tell every request whose pull request is merged into the commit applied (HEAD) and that is
    still open. Merges are never missed: a run that was skipped or cancelled is caught up by the next one, and
    a request is closed once told, so it is told once.

    When apply failed for a product the request changed, its requester hears that once (label `apply-failed`)
    and the request stays open, so the run that succeeds tells them it is done. Others are told as usual.
    """
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    waiting: dict[int, dict[str, Any]] = {
        i["number"]: i
        for i in gh.paginate(path("repos", org, cfg["request_repo"], "issues") + "?state=open&labels=access-request")
        if not i.get("pull_request")
    }
    if not waiting:
        return
    recent = gh.get(path("repos", org, repo, "pulls") + "?state=closed&sort=updated&direction=desc&per_page=100")
    for pr in recent or []:
        number = request_number(cfg, pr)
        merge = str(pr.get("merge_commit_sha") or "")
        if number not in waiting or not pr.get("merged_at") or not SHA.match(merge) or not _applied(root, merge):
            continue
        issue = waiting.pop(number)
        login = login_of(issue.get("user")) or None
        files = files_at(root, merge)
        try:
            before: Files | None = files_at(root, f"{merge}^1")
        except subprocess.CalledProcessError:
            before = None
        changed = {
            str(d.get("product"))
            for p, d in {**(before or {}), **files}.items()
            if (before or {}).get(p) != files.get(p)
        }
        if changed & failed_products:
            if "apply-failed" not in {x.get("name") for x in issue.get("labels") or []}:
                tell(
                    gh,
                    cfg,
                    number,
                    f"Approved in {pr['html_url']}, but applying it failed. DevSecOps has been told.",
                    label="apply-failed",
                )
            continue
        tell(gh, cfg, number, applied_message(files, before, login, pr["html_url"]), close_as="completed", label="done")


SHA = re.compile(r"^[0-9a-f]{40}$")


def _applied(root: str, sha: str) -> bool:
    """True when commit `sha` is part of HEAD, the commit just applied."""
    r = subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", sha, "HEAD"], capture_output=True)
    return r.returncode == 0


def declined(gh: GitHubClient, cfg: Config, files: Files, n: int) -> None:
    """PR n was closed unmerged: quote the latest comment from someone who could have approved it, and close the
    request. Only the product's admins (as the files are on main) and the backup team are quoted: anyone else's
    words would read as the decision."""
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    pr = gh.get(path("repos", org, repo, "pulls", n))
    if pr.get("merged_at"):
        return
    number, _ = request_of(gh, cfg, pr)
    if not number:
        return
    changed = {f["filename"] for f in gh.paginate(path("repos", org, repo, "pulls", n, "files"))}
    deciders = {m for p in changed if p in files for m in admins_of(files[p])}
    if cfg.get("backup_team"):
        deciders |= {login_of(m) for m in gh.paginate(path("orgs", org, "teams", cfg["backup_team"], "members"))}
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
