"""The commit apply last applied in full: a tag on the access repository (config.yaml `applied_tag`).

apply compares the files with that commit to find teams that are new to the files, whatever started the run.
It moves the tag only after a run with no failure and no refusal. The tag is written with APPLIED_TOKEN when
set (a token for the access repository only, with Contents write), so the apply token needs no Contents access
on every repository.
"""

from __future__ import annotations

import os
import re

from .github import GitHubClient, path
from .model import Config

SHA = re.compile(r"^[0-9a-f]{40}$")


def tag(cfg: Config) -> str:
    return str(cfg.get("applied_tag") or "access-applied")


def _client(gh: GitHubClient) -> GitHubClient:
    return gh.with_token(os.environ["APPLIED_TOKEN"]) if os.environ.get("APPLIED_TOKEN") else gh


def read(gh: GitHubClient, cfg: Config) -> str | None:
    """The SHA the tag points at, or None when there is no tag yet."""
    gh = _client(gh)
    repo = path("repos", cfg["org"], cfg.get("access_repo", "github-access"))
    ref = gh.get(f"{repo}{path('git', 'ref', 'tags', tag(cfg))}", ok=(404,))
    target = (ref or {}).get("object") or {}
    sha = str(target.get("sha") or "")
    if ref and (target.get("type") != "commit" or not SHA.match(sha)):
        raise ValueError(f"tag {tag(cfg)} must point at a commit, not {target.get('type')!r}")
    return sha or None


def move(gh: GitHubClient, cfg: Config, sha: str) -> None:
    """Point the tag at `sha`, creating it the first time."""
    if not SHA.match(sha):
        raise ValueError(f"not a commit SHA: {sha!r}")
    writer = _client(gh)
    repo = path("repos", cfg["org"], cfg.get("access_repo", "github-access"))
    moved = writer.request(
        "PATCH", f"{repo}{path('git', 'refs', 'tags', tag(cfg))}", {"sha": sha, "force": True}, ok=(404, 422)
    )
    if moved.status in (404, 422):
        writer.request("POST", f"{repo}/git/refs", {"ref": f"refs/tags/{tag(cfg)}", "sha": sha})
