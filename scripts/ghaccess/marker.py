"""What apply has done before, kept on the access repository as two tags.

- `access-applied` (config.yaml `applied_tag`): the commit apply last applied in full. apply compares the files
  with it to find teams that are new to the files, whatever started the run, and moves it only after a run with
  no failure and no refusal.
- `access-managed` (config.yaml `managed_tag`): a commit holding `managed.json`, the teams apply has created or
  taken over. It is written as soon as a team is created, so a run that fails or is refused later never makes
  the next run see that team as made by hand, and one product's refusal or failure never holds back another's.

Both are read and written with APPLIED_TOKEN when set (a token for the access repository only, with Contents
write), so the apply token needs no Contents access on every repository. Protect both tags with a ruleset.
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

from .github import GitHubClient, path
from .model import Config

SHA = re.compile(r"^[0-9a-f]{40}$")
RECORD = "managed.json"


class MarkerError(Exception):
    """A tag apply relies on is not what it should be. apply stops: nothing is changed."""


def tag(cfg: Config) -> str:
    return str(cfg.get("applied_tag") or "access-applied")


def managed_tag(cfg: Config) -> str:
    return str(cfg.get("managed_tag") or "access-managed")


def _client(gh: GitHubClient) -> GitHubClient:
    return gh.with_token(os.environ["APPLIED_TOKEN"]) if os.environ.get("APPLIED_TOKEN") else gh


def _repo(cfg: Config) -> str:
    return path("repos", cfg["org"], cfg.get("access_repo", "github-access"))


def _commit_of(gh: GitHubClient, cfg: Config, name: str) -> str | None:
    """The commit tag `name` points at, through an annotated tag if it is one; None when there is no tag."""
    ref = gh.get(f"{_repo(cfg)}{path('git', 'ref', 'tags', name)}", ok=(404,))
    if not ref:
        return None
    target: dict[str, Any] = ref.get("object") or {}
    for _ in range(5):  # an annotated tag points at a tag object; peel it, a few levels at most
        if target.get("type") != "tag":
            break
        tag_object = gh.get(f"{_repo(cfg)}{path('git', 'tags', str(target.get('sha')))}") or {}
        target = tag_object.get("object") or {}
    sha = str(target.get("sha") or "")
    if target.get("type") != "commit" or not SHA.match(sha):
        raise MarkerError(f"The tag `{name}` must point at a commit, not at {target.get('type') or 'nothing'}.")
    return sha


def _point(gh: GitHubClient, cfg: Config, name: str, sha: str) -> None:
    """Point tag `name` at commit `sha`, creating it the first time."""
    if not SHA.match(sha):
        raise ValueError(f"not a commit SHA: {sha!r}")
    moved = gh.request(
        "PATCH", f"{_repo(cfg)}{path('git', 'refs', 'tags', name)}", {"sha": sha, "force": True}, ok=(404, 422)
    )
    if moved.status in (404, 422):
        gh.request("POST", f"{_repo(cfg)}/git/refs", {"ref": f"refs/tags/{name}", "sha": sha})


def read(gh: GitHubClient, cfg: Config) -> str | None:
    """The commit last applied in full, or None when there is no tag yet."""
    return _commit_of(_client(gh), cfg, tag(cfg))


def move(gh: GitHubClient, cfg: Config, sha: str) -> None:
    _point(_client(gh), cfg, tag(cfg), sha)


class Managed:
    """The teams apply has created or taken over, as recorded on the tag `access-managed`."""

    def __init__(self, gh: GitHubClient, cfg: Config) -> None:
        self.gh, self.cfg = _client(gh), cfg
        self.commit = _commit_of(self.gh, cfg, managed_tag(cfg))
        self.teams: set[str] = set()
        if self.commit:
            got = self.gh.get(f"{_repo(cfg)}{path('contents', RECORD)}?ref={self.commit}") or {}
            try:
                data = json.loads(base64.b64decode(str(got.get("content") or "")).decode())
                self.teams = {str(t).lower() for t in data["teams"]}
            except (ValueError, KeyError, TypeError) as err:
                raise MarkerError(f"`{RECORD}` on the tag `{managed_tag(cfg)}` can't be read: {err}") from err

    def add(self, teams: set[str] | frozenset[str]) -> None:
        """Record `teams` too: one commit, with the previous record as its parent, and the tag moved to it."""
        new = {t.lower() for t in teams} - self.teams
        if not new:
            return
        everything = sorted(self.teams | new)
        text = json.dumps({"teams": everything}, indent=1) + "\n"
        entry = {"path": RECORD, "mode": "100644", "type": "blob", "content": text}
        tree = self.gh.request("POST", f"{_repo(self.cfg)}/git/trees", {"tree": [entry]}).data
        body = {
            "message": f"Managed teams: {', '.join(sorted(new))}",
            "tree": tree["sha"],
            "parents": [self.commit] if self.commit else [],
        }
        commit = self.gh.request("POST", f"{_repo(self.cfg)}/git/commits", body).data
        _point(self.gh, self.cfg, managed_tag(self.cfg), commit["sha"])
        self.commit, self.teams = commit["sha"], set(everything)
