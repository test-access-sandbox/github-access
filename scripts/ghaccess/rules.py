"""The rules every product file must follow. No GitHub calls."""

from __future__ import annotations

import datetime
import os

from .model import (
    ADMINS_LEVELS,
    EMAIL,
    LEVEL,
    LOGIN,
    MAX_DEPTH,
    MAX_MEMBERS,
    MODES,
    RANK,
    REPO,
    TEAM,
    Config,
    Files,
    admins_level,
    admins_of,
    chain_of,
    mode_of,
)


def check(cfg: Config, files: Files, today: datetime.date | None = None) -> list[str]:
    """Every rule a product file must follow. Returns a list of problems, empty when all is well."""
    errs: list[str] = []
    repo_files: dict[str, set[str]] = {}
    team_files: dict[str, str] = {}
    today = today or datetime.date.today()
    if admins_level(cfg) not in ADMINS_LEVELS:
        errs.append(f"config.yaml: `admins_on_access_repo` must be one of {', '.join(ADMINS_LEVELS)}")
    # Names the machinery uses: no product file may claim them.
    reserved_repos = {str(cfg.get(k) or "").lower() for k in ("access_repo", "request_repo")} | {".github"}
    reserved_repos.discard("")
    reserved_teams = {
        str(cfg.get(k) or "").lower() for k in ("access_repo", "request_repo", "backup_team", "everyone_team")
    }
    reserved_teams |= {str(t).lower() for t in cfg.get("keep_teams") or []}
    reserved_teams.discard("")

    def claims(r: object) -> bool:
        return str(r).lower() in reserved_repos

    for path, d in files.items():

        def e(msg: str, path: str = path) -> None:
            errs.append(f"{path}: {msg}")

        p = d.get("product")
        if not p or os.path.basename(path) != f"{p}.yaml":
            e("`product:` must match the file name")
            continue
        people = d.get("people") or {}
        known = {str(login).lower() for login in people}
        if len(known) != len(people):
            e("someone is under people twice, spelled with different capitals: GitHub logins ignore case")
        for login, mail in people.items():
            if not LOGIN.match(str(login)):
                e(f"`{login}` is not a GitHub login")
            if not EMAIL.match(str(mail or "")):
                e(f"{login} needs a work email under people")
        if "owners" in d:
            e(f"`owners:` is no longer used: the people in `{p}-admins` approve changes. Remove it")
        if mode_of(d) not in MODES:
            e(f"`mode:` must be one of {', '.join(MODES)}")
        infra = set(d.get("infrastructure") or [])
        for r in sorted(map(str, infra)):
            if not REPO.match(r):
                e(f"`{r}` is not a repository name")
            elif claims(r):
                e(f"`{r}` is kept for the access machinery: no product may list it")
        teams = d.get("teams") or {}
        if p not in teams:
            e(f"needs the product team `{p}`")
        if f"{p}-admins" not in teams or not admins_of(d):
            e(f"needs `{p}-admins` with at least one person: they approve changes to this file")
        for name, t in teams.items():
            t = t or {}
            where = f"team {name}"
            if name == cfg["everyone_team"]:
                e(f"{where}: this name is kept for the all-members team")
            elif str(name).lower() in reserved_teams:
                e(f"{where}: this name is kept for the access machinery (config.yaml)")
            if name != p and not name.startswith(p + "-"):
                e(f"{where}: the name must start with `{p}-`")
            if not TEAM.match(str(name)):
                e(f"{where}: the name may only use lowercase letters, digits and hyphens")
            if name in team_files:
                e(f"{where}: also declared in {team_files[name]}")
            team_files[name] = path
            parent = t.get("parent")
            if name == p and parent:
                e(f"{where}: the product team has no parent")
            if name != p and parent not in teams:
                e(f"{where}: `parent:` must be a team in this file")
            elif name != p:
                if parent != p:  # a child inherits its parent's access: under -admins it would have Admin
                    e(f"{where}: `parent:` must be the product team `{p}`")
                chain = chain_of(teams, name)
                last = (teams.get(chain[-1]) or {}).get("parent")
                if last in chain:
                    e(f"{where}: `parent:` goes round in a loop ({' -> '.join([*chain, str(last)])})")
                elif last in teams:
                    e(f"{where}: nested too deep: at most {MAX_DEPTH} levels below `{p}`")
            perm = t.get("permission")
            if perm not in LEVEL:
                e(f"{where}: permission must be one of {', '.join(LEVEL)}")
                continue
            if perm == "admin" and not name.endswith("-admins"):
                e(f"{where}: only an -admins team may have admin")
            if perm == "maintain" and not name.endswith("-maintainers"):
                e(f"{where}: only a -maintainers team may have maintain")
            members = t.get("members") or []
            if len(members) != len({str(m).lower() for m in members}):
                e(f"{where}: someone is listed twice")
            for m in members:
                if str(m).lower() not in known:
                    e(f"{where}: {m} must be listed under people, with their email")
            for suffix, most in MAX_MEMBERS.items():
                if name.endswith(suffix) and len(members) > most:
                    e(f"{where}: {len(members)} people, at most {most}")
            repos = t.get("repositories") or []
            writes_infra = sorted(infra & set(repos))
            if writes_infra and RANK[LEVEL[perm]] >= RANK["push"] and perm not in ("maintain", "admin"):
                e(f"{where}: developers only read infrastructure ({', '.join(writes_infra)})")
            for r in repos:
                if not REPO.match(str(r)):
                    e(f"{where}: `{r}` is not a repository name")
                elif claims(r):
                    e(f"{where}: `{r}` is kept for the access machinery: no product may list it")
                repo_files.setdefault(str(r).lower(), set()).add(path)  # GitHub names ignore case
        admins_team = teams.get(f"{p}-admins")
        if isinstance(admins_team, dict):
            # The admins approve every change to the file, so they hold Admin on everything it reaches.
            everything = {str(r) for t in teams.values() for r in (t or {}).get("repositories") or []}
            everything |= {str(oc["repository"]) for oc in d.get("outside_collaborators") or [] if oc.get("repository")}
            if admins_team.get("permission") != "admin":
                e(f"team {p}-admins: permission must be admin")
            missing = sorted(everything - {str(r) for r in admins_team.get("repositories") or []})
            if missing:
                e(f"team {p}-admins: needs every repository of the product (missing: {', '.join(missing)})")
        for oc in d.get("outside_collaborators") or []:
            who = f"outside collaborator {oc.get('login')}"
            for key in ("login", "repository", "permission", "sponsor", "reason", "expires"):
                if not oc.get(key):
                    e(f"{who}: needs `{key}`")
            if oc.get("login") and not LOGIN.match(str(oc["login"])):
                e(f"{who}: `{oc['login']}` is not a GitHub login")
            if oc.get("repository") and not REPO.match(str(oc["repository"])):
                e(f"{who}: `{oc['repository']}` is not a repository name")
            elif oc.get("repository") and claims(oc["repository"]):
                e(f"{who}: `{oc['repository']}` is kept for the access machinery: no product may list it")
            if oc.get("permission") not in ("read", "triage", "write"):
                e(f"{who}: write at most")
            if oc.get("sponsor") and str(oc["sponsor"]).lower() not in known:
                e(f"{who}: the sponsor must be listed under people")
            exp = oc.get("expires")
            if isinstance(exp, datetime.date) and exp < today:
                e(f"{who}: expired on {exp}; renew it or remove the entry")
            if oc.get("repository"):
                repo_files.setdefault(str(oc["repository"]).lower(), set()).add(path)
    for r, paths in sorted(repo_files.items()):
        if len(paths) > 1:
            errs.append(f"repository {r} is in more than one product file: {', '.join(sorted(paths))}")
    return errs
