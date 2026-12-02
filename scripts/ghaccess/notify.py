"""Telling the requester: the comments on request issues after apply, or when a pull request is declined."""

from __future__ import annotations

import re
import subprocess
from typing import Any

from .changes import lowered, raised
from .github import GitHubClient, path
from .model import PLAN_MARK, WORD, Config, Files, access_of, files_at, mode_of


def request_of(cfg: Config, pr: dict[str, Any]) -> tuple[int | None, str | None]:
    """The request issue a pull request came from, and who asked: (number, login) or (None, None)."""
    body = pr.get("body") or ""
    m = re.search(rf"Request: {re.escape(cfg['org'])}/{re.escape(cfg['request_repo'])}#(\d+)", body)
    who = re.search(r"Requested by @([A-Za-z0-9-]+)", body)
    return (int(m.group(1)), who.group(1) if who else None) if m else (None, None)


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


def notify_applied(gh: GitHubClient, cfg: Config, files: Files, sha: str, failed: bool, root: str) -> None:
    """After apply on a merge: tell each request the merge came from what the requester has now."""
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    for pr in gh.get(path("repos", org, repo, "commits", sha, "pulls")) or []:
        number, login = request_of(cfg, pr)
        if not number:
            continue
        if failed:
            tell(gh, cfg, number, f"Approved in {pr['html_url']}, but applying it failed. DevSecOps has been told.")
            continue
        try:
            before: Files | None = files_at(root, f"{sha}^1")
        except subprocess.CalledProcessError:
            before = None
        text = applied_message(files, before, login, pr["html_url"])
        tell(gh, cfg, number, text, close_as="completed", label="done")


def declined(gh: GitHubClient, cfg: Config, n: int) -> None:
    """PR n was closed unmerged: quote the latest human comment on the request, and close it."""
    org, repo = cfg["org"], cfg.get("access_repo", "github-access")
    pr = gh.get(path("repos", org, repo, "pulls", n))
    if pr.get("merged_at"):
        return
    number, _ = request_of(cfg, pr)
    if not number:
        return
    # Comments have created_at; reviews have submitted_at instead.
    said = [
        (c.get("created_at") or c.get("submitted_at") or "", c["user"]["login"], c.get("body") or "")
        for c in gh.paginate(path("repos", org, repo, "issues", n, "comments"))
        + gh.paginate(path("repos", org, repo, "pulls", n, "reviews"))
        if c["user"]["type"] != "Bot" and (c.get("body") or "").strip() and PLAN_MARK not in (c.get("body") or "")
    ]
    if said:
        _, who, text = max(said)
        reason = "\n".join("> " + line for line in text.strip().splitlines())
        msg = f"Declined by @{who} in {pr['html_url']}:\n\n{reason}"
    else:
        msg = f"Declined in {pr['html_url']} with no reason given. Ask the product's admins, or open a new request."
    tell(gh, cfg, number, msg, close_as="not_planned", label="declined")
