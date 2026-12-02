"""The product files: reading them, and what access they give.

A product file (teams/<product>.yaml) is kept as the plain dict YAML gives, so the rules, the plan and the
approval logic all read the same structure the people editing the files see.
"""

from __future__ import annotations

import copy
import glob
import os
import re
import stat
import subprocess
from typing import Any

import yaml

Config = dict[str, Any]
ProductFile = dict[str, Any]
Files = dict[str, ProductFile]  # path relative to the repository root (teams/x.yaml) -> its content

LEVEL = {"read": "pull", "triage": "triage", "write": "push", "maintain": "maintain", "admin": "admin"}
RANK = {"pull": 0, "triage": 1, "push": 2, "maintain": 3, "admin": 4}
WORD = {"pull": "Read", "triage": "Triage", "push": "Write", "maintain": "Maintain", "admin": "Admin"}
MAX_MEMBERS = {"-maintainers": 3, "-admins": 2}
MODES = ("additive", "enforce")
MAX_DEPTH = 3  # teams below the product team: product -> child -> grandchild -> great-grandchild
PLAN_MARK = "<!-- access-plan -->"
APPROVAL_MARK = "<!-- access-approval -->"
LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
# A plain address: no quotes, brackets, `#` or `:`, so it is a plain YAML scalar and safe in any message.
EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
# Names that go into API paths. GitHub's own limits; `.` and `..` are never repository names.
REPO = re.compile(r"^(?!\.\.?$)[A-Za-z0-9._-]{1,100}$")
TEAM = re.compile(r"^[a-z0-9][a-z0-9-]*$")  # the name is also the team's slug, so: lowercase, digits, hyphens
GIT_REF = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./^~-]*$")  # HEAD, a SHA, SHA^1: never an option


def load(root: str) -> tuple[Config, Files]:
    """config.yaml and every teams/*.yaml under `root`.

    Raises ValueError for a symbolic link: a pull request could point a product file at any file on the runner.
    """
    for p in ("config.yaml", "teams"):
        _no_link(root, p)
    with open(os.path.join(root, "config.yaml")) as f:
        cfg: Config = yaml.safe_load(f)
    files: Files = {}
    for path in sorted(glob.glob(os.path.join(root, "teams", "*.yaml"))):
        _no_link(root, os.path.relpath(path, root))
        with open(path) as f:
            files[os.path.relpath(path, root)] = yaml.safe_load(f) or {}
    return cfg, files


def _no_link(root: str, rel: str) -> None:
    full = os.path.join(root, rel)
    if os.path.lexists(full) and stat.S_ISLNK(os.lstat(full).st_mode):
        raise ValueError(f"{rel} is a symbolic link: product files and config.yaml must be plain files")


def git_output(root: str, *args: str) -> str:
    return subprocess.run(["git", "-C", root, *args], check=True, capture_output=True, text=True).stdout


def normalize(files: Files) -> Files:
    """A copy with every login in lower case. GitHub logins ignore case, so `Ann` and `ann` are one person.

    `check` runs on the files as written (it rejects two spellings of one login); everything after it works
    on normalized files and on lower-cased logins from the API.
    """
    out: Files = {}
    for p, d in files.items():
        d = copy.deepcopy(d)
        if isinstance(d.get("people"), dict):
            d["people"] = {_low(k): v for k, v in d["people"].items()}
        for t in (d.get("teams") or {}).values():
            if isinstance(t, dict) and isinstance(t.get("members"), list):
                t["members"] = [_low(m) for m in t["members"]]
        for oc in d.get("outside_collaborators") or []:
            if isinstance(oc, dict):
                for key in ("login", "sponsor"):
                    if key in oc:
                        oc[key] = _low(oc[key])
        out[p] = d
    return out


def _low(value: Any) -> Any:
    return value.lower() if isinstance(value, str) else value


def files_at(root: str, ref: str, *, normalized: bool = True) -> Files:
    """The product files as they are at a git ref, e.g. the pull request's base, with logins normalized.

    Raises subprocess.CalledProcessError when git can't read the ref (e.g. a commit with no parent).
    """
    if not GIT_REF.match(ref):
        raise ValueError(f"not a git ref: {ref!r}")
    out: Files = {}
    for line in git_output(root, "ls-tree", ref, "teams/").splitlines():
        meta, _, name = line.partition("\t")
        if not name.endswith(".yaml"):
            continue
        mode = meta.split()[0]
        if mode not in ("100644", "100755"):  # 120000 is a symbolic link
            raise ValueError(f"{name} at {ref} is not a plain file (git mode {mode})")
        out[name] = yaml.safe_load(git_output(root, "show", f"{ref}:{name}")) or {}
    return normalize(out) if normalized else out


ADMINS_LEVELS = ("read", "triage", "write")  # what product admins may get on the access repository


def admins_level(cfg: Config) -> str:
    """config.yaml `admins_on_access_repo`: the product admins' level on the access repository. Default triage:
    they can review and close (decline) pull requests, but not push."""
    return str(cfg.get("admins_on_access_repo") or "triage")


def mode_of(d: ProductFile) -> str:
    return str(d.get("mode") or "additive")


def admins_of(d: ProductFile) -> list[str]:
    """The people who approve changes to this product file: its -admins team."""
    p = d.get("product")
    return list(((d.get("teams") or {}).get(f"{p}-admins") or {}).get("members") or [])


def chain_of(teams: dict[str, Any], name: str) -> list[str]:
    """`name` and its parents, nearest first. Stops at a missing team, a loop, or past MAX_DEPTH parents.

    `check` rejects loops and deep nesting; this bound keeps every caller finite on files it has not checked.
    """
    chain: list[str] = []
    cur: Any = name
    while cur and cur in teams and cur not in chain and len(chain) <= MAX_DEPTH:
        chain.append(cur)
        cur = (teams[cur] or {}).get("parent")
    return chain


def access_of(files: Files, login: str) -> dict[str, str]:
    """{repo: level} that `login` gets from the files, counting what child teams inherit."""
    out: dict[str, str] = {}
    for d in files.values():
        teams = d["teams"]
        for name, t in teams.items():
            if login not in (t.get("members") or []):
                continue
            for tn in chain_of(teams, name):
                lvl = LEVEL[teams[tn]["permission"]]
                for r in teams[tn].get("repositories") or []:
                    if RANK[lvl] > RANK.get(out.get(r, ""), -1):
                        out[r] = lvl
    return out
