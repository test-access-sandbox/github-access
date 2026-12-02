"""Where a pull request came from, from facts nobody can edit.

Never from the pull request's description or a commit's author line: both are free text. Instead:
- the bot's pull requests are the ones the access App opened (`<app slug>[bot]`, the App's own account);
- the request it came from is its branch, `request-<N>`, in this repository (not a fork), confirmed by the
  App's own comment on request issue N naming the pull request: a branch renamed to another number has no such
  comment;
- who asked is the author of request issue N, read through the API;
- a pull request only the App wrote has only commits the App made through the API: authored by the App and
  verified (signed by GitHub). Any other commit means a person pushed, and the pull request is judged as theirs.
"""

from __future__ import annotations

import os
import re
from typing import Any

from .github import GitHubClient, path
from .model import Config

BRANCH = re.compile(r"^request-([1-9][0-9]{0,9})$")


def app_login(cfg: Config) -> str | None:
    """The access App's account, `<slug>[bot]` in lower case: APP_SLUG from the workflow, or config `app_slug`."""
    slug = os.environ.get("APP_SLUG") or cfg.get("app_slug")
    return f"{slug}[bot]".lower() if slug else None


def login_of(user: Any) -> str:
    return str((user or {}).get("login") or "").lower()


def by_app(cfg: Config, pr: dict[str, Any]) -> bool:
    """True when the access App opened the pull request."""
    app = app_login(cfg)
    return bool(app) and login_of(pr.get("user")) == app and (pr.get("user") or {}).get("type") == "Bot"


def request_number(cfg: Config, pr: dict[str, Any]) -> int | None:
    """The request issue a pull request of the App came from: its branch `request-N` in this repository."""
    if not by_app(cfg, pr):
        return None
    head = pr.get("head") or {}
    repo = str(((head.get("repo") or {}).get("full_name")) or "").lower()
    if repo != f"{cfg['org']}/{cfg.get('access_repo', 'github-access')}".lower():
        return None
    m = BRANCH.match(str(head.get("ref") or ""))
    return int(m.group(1)) if m else None


def requester(gh: GitHubClient, cfg: Config, number: int) -> str | None:
    """Who opened request issue `number`, from the API. None when there is no such issue."""
    issue = gh.get(path("repos", cfg["org"], cfg["request_repo"], "issues", number), ok=(404, 410))
    if not issue or issue.get("pull_request"):
        return None
    return login_of(issue.get("user")) or None


def confirmed(gh: GitHubClient, cfg: Config, number: int, pr: dict[str, Any]) -> bool:
    """True when the App opened pull request `pr` and its own comment on request issue `number` links to it.

    The branch name alone is not proof: anyone who may push can rename a branch to `request-<another N>`. Only
    the App comments as the App, and it names the pull request it opened for each request.
    """
    app, url = app_login(cfg), str(pr.get("html_url") or "")
    if not app or not url or not by_app(cfg, pr):
        return False
    link = re.compile(re.escape(url) + r"(?![0-9A-Za-z/])")  # .../pull/1 is not .../pull/12
    comments = gh.paginate(path("repos", cfg["org"], cfg["request_repo"], "issues", number, "comments"))
    return any(login_of(c.get("user")) == app and link.search(c.get("body") or "") for c in comments)


def request_of(gh: GitHubClient, cfg: Config, pr: dict[str, Any]) -> tuple[int | None, str | None]:
    """(request issue number, who asked) for a pull request the App opened for that request, else (None, None)."""
    number = request_number(cfg, pr)
    if number is None or not confirmed(gh, cfg, number, pr):
        return None, None
    return number, requester(gh, cfg, number)


def app_made(cfg: Config, commit: dict[str, Any]) -> bool:
    """True for a commit the App made through the API: authored by the App, and verified by GitHub."""
    app = app_login(cfg)
    verified = ((commit.get("commit") or {}).get("verification") or {}).get("verified") is True
    return (
        bool(app)
        and verified
        and login_of(commit.get("author")) == app
        and login_of(commit.get("committer")) in (app, "web-flow")
    )
