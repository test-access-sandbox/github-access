"""The changes that make GitHub match the files, and applying them.

A plan is a list of `Step`s: plain data (a description and one API call), so it can be printed, tested and
compared without a network. Removals in additive products are not steps: they are listed as *held*.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .github import GitHubClient, GitHubError, path
from .model import LEVEL, MAX_DEPTH, RANK, WORD, Config, Files, admins_level, mode_of
from .state import OrgState, current


@dataclass
class DesiredTeam:
    parent: str | None
    members: set[str]
    repos: dict[str, str]  # repo -> permission (pull, triage, push, maintain, admin)
    mode: str


@dataclass(frozen=True)
class Step:
    """One change: a description for people, and the API call that makes it."""

    description: str
    method: str
    path: str
    body: dict[str, Any] | None = None
    parent_team: str | None = None  # set body["parent_team_id"] to this team's id when applied
    creates_team: str | None = None  # remember the new team's id, for its child teams
    needs: str | None = None  # the description of a step that must have worked first, or this one is skipped


@dataclass(frozen=True)
class Blocker:
    """A note that means part of the files could not be applied: someone not in the org, a missing repository."""

    note: str
    login: str | None = None
    repo: str | None = None


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    team_ids: dict[str, int] = field(default_factory=dict)  # existing teams; apply adds the ones it creates
    refused: list[str] = field(default_factory=list)  # why some products' changes must not be applied
    refused_products: set[str] = field(default_factory=set)  # those products
    blockers: list[Blocker] = field(default_factory=list)  # notes that mean a change could not be made


def desired(
    cfg: Config, files: Files, org_members: set[str] | list[str]
) -> tuple[dict[str, DesiredTeam], set[str], dict[tuple[str, str], str], dict[str, str]]:
    """What GitHub should look like: teams, the repositories the files manage, outside collaborators, modes."""
    teams: dict[str, DesiredTeam] = {}
    managed: set[str] = set()
    outside: dict[tuple[str, str], str] = {}
    modes: dict[str, str] = {}
    for d in files.values():
        mode = mode_of(d)
        for name, t in d["teams"].items():
            repos = dict.fromkeys(t.get("repositories") or [], LEVEL[t["permission"]])
            teams[name] = DesiredTeam(t.get("parent"), set(t.get("members") or []), repos, mode)
            managed |= set(repos)
            modes.update(dict.fromkeys(repos, mode))
        for oc in d.get("outside_collaborators") or []:
            outside[(oc["repository"], oc["login"])] = LEVEL[oc["permission"]]
            managed.add(oc["repository"])
            modes[oc["repository"]] = mode
    teams[cfg["everyone_team"]] = DesiredTeam(None, set(org_members), {cfg["request_repo"]: "pull"}, "enforce")
    # Admins review their product's pull requests on the access repository, and decline them by closing them.
    # Triage allows both. Write would let them push branches, and a branch's workflow could use the App's key
    # or post a status: never more than the config says (default triage).
    if cfg.get("access_repo"):
        level = LEVEL[admins_level(cfg)]
        for name, dt in teams.items():
            if name.endswith("-admins"):
                dt.repos[cfg["access_repo"]] = level
    return teams, managed, outside, modes


def plan(
    cfg: Config,
    files: Files,
    gh: GitHubClient,
    before: Files | None = None,
    where: str = "on main",
    taken: set[str] | frozenset[str] = frozenset(),
) -> Plan:
    """Read GitHub and work out the changes that make it match the files.

    With `before` (the files on main, or as last applied), a team that is new in the files but already exists in
    GitHub is refused: taking it over would keep whoever is in it and whatever it reaches. The backup team
    adopts such a team on purpose, by naming it in config.yaml `adopt_teams`. A refusal concerns the product
    that declares the team: `refused_products`. `taken` are the teams apply already created or took over (its
    record, see marker.py): never refused, whatever `before` is.
    """
    teams_d, managed, _, _ = desired(cfg, files, [])
    now = current(cfg, managed, [*teams_d, *([cfg["backup_team"]] if cfg.get("backup_team") else [])], gh)
    out = diff(cfg, files, now)
    if before is not None:
        declared = {t for d in before.values() for t in d.get("teams") or {}}
        adopt = {str(t) for t in cfg.get("adopt_teams") or []}
        product_of = {t: str(d.get("product")) for d in files.values() for t in d.get("teams") or {}}
        for slug in sorted(set(teams_d) - declared - set(taken) - {cfg["everyone_team"]} - adopt):
            if slug in now.teams:
                out.refused.append(
                    f"Team `{slug}` already exists in GitHub and is in no product file {where}. Taking it over "
                    f"would keep its members and access. If that is intended, the `{cfg.get('backup_team')}` team "
                    f"adds `{slug}` to `adopt_teams` in config.yaml first."
                )
                out.refused_products.add(product_of[slug])
    return out


def diff(cfg: Config, files: Files, now: OrgState) -> Plan:
    """The changes from `now` to the files. Pure: no GitHub calls."""
    org = cfg["org"]
    teams_d, managed, outside, modes = desired(cfg, files, now.members)
    out = Plan(team_ids={s: t.id for s, t in now.teams.items()})
    keep = set(cfg.get("keep_teams") or [])
    special = {cfg["request_repo"], cfg.get("access_repo") or cfg["request_repo"]}

    def remove(desc: str, step: Step, additive: bool) -> None:
        """A removal: done in enforce mode; in additive mode only listed, as what enforce would remove."""
        if additive:
            out.held.append(desc)
        else:
            out.steps.append(step)

    def ancestors(slug: str) -> list[str]:
        chain: list[str] = []
        cur = teams_d[slug].parent if slug in teams_d else None
        while cur and cur not in chain and cur != slug and len(chain) <= MAX_DEPTH:  # bounded: no loops
            chain.append(cur)
            cur = teams_d[cur].parent if cur in teams_d else None
        return chain

    def inherited(slug: str, lvl: str, listed: dict[str, str]) -> bool:
        """`slug` is listed on a repository at no more than a team above it in GitHub is listed at. A child team
        has its parent's access: whether GitHub lists it with that access or it was given the same directly,
        removing it changes nothing while the parent keeps it; when the parent goes, the next run sees it alone."""
        seen: list[str] = []
        cur = now.parents.get(slug) or (now.teams[slug].parent if slug in now.teams else None)
        while cur and cur not in seen and len(seen) <= MAX_DEPTH:
            if RANK.get(listed.get(cur, ""), -1) >= RANK.get(lvl, 99):
                return True
            seen.append(cur)
            cur = now.parents.get(cur) or (now.teams[cur].parent if cur in now.teams else None)
        return False

    # Teams, parents first.
    order = sorted(teams_d, key=lambda s: (len(ancestors(s)), s))
    for slug in order:
        want = teams_d[slug]
        have = now.teams.get(slug)
        if have is None:
            out.steps.append(
                Step(
                    f"Create team `{slug}`" + (f" under `{want.parent}`" if want.parent else ""),
                    "POST",
                    path("orgs", org, "teams"),
                    {"name": slug, "privacy": "closed"},
                    parent_team=want.parent,
                    creates_team=slug,
                )
            )
        elif have.parent != want.parent:
            out.steps.append(
                Step(
                    f"Move team `{slug}` under `{want.parent}`",
                    "PATCH",
                    path("orgs", org, "teams", slug),
                    {} if want.parent else {"parent_team_id": None},
                    parent_team=want.parent,
                )
            )

    # Members.
    for slug in order:
        wanted = teams_d[slug].members
        current_members = now.teams[slug].members if slug in now.teams else {}
        for login in sorted(wanted - set(current_members)):
            if login not in now.members:
                note = f"@{login} is not a member of {org}, so is not added to `{slug}`. Invite them to the org first."
                out.notes.append(note)
                out.blockers.append(Blocker(note, login=login))
                continue
            out.steps.append(
                Step(
                    f"Add @{login} to `{slug}`",
                    "PUT",
                    path("orgs", org, "teams", slug, "memberships", login),
                    {"role": "member"},
                )
            )
        for login, role in sorted(current_members.items()):
            if login not in wanted:
                remove(
                    f"Remove @{login} from `{slug}` (not in the file)",
                    Step(
                        f"Remove @{login} from `{slug}` (not in the file)",
                        "DELETE",
                        path("orgs", org, "teams", slug, "memberships", login),
                    ),
                    teams_d[slug].mode == "additive",
                )
            elif role == "MAINTAINER" and login not in now.owners:  # GitHub makes org owners maintainers
                out.steps.append(
                    Step(
                        f"Make @{login} a plain member of `{slug}` (the team-maintainer role is not used)",
                        "PUT",
                        path("orgs", org, "teams", slug, "memberships", login),
                        {"role": "member"},
                    )
                )

    # Team access to repositories. The access and request repositories are enforced whatever the modes: the
    # backup team at Write or more, admins at their level on the access repo, everyone at Read on the request
    # repo, keep_teams left as they are, and nothing else. Never before the backup team is there: no lock-out.
    backup = cfg.get("backup_team")
    guard: dict[str, str] = {}  # repo -> the step that gives the backup team access there
    unguarded: set[str] = set()  # the machinery's repositories where nothing is removed
    for r in sorted(managed | special):
        if r not in now.existing_repos:
            out.notes.append(f"Repository `{r}` does not exist in {org}.")
            out.blockers.append(Blocker(out.notes[-1], repo=r))
            continue
        want_teams = {s: t.repos[r] for s, t in teams_d.items() if r in t.repos}
        have_teams = now.repos.get(r, {})
        if r in special and backup and RANK.get(have_teams.get(backup, ""), -1) < RANK["push"]:
            want_teams[backup] = "push"  # the backup team merges and changes the machinery: at least Write
        if r in special and backup and backup in have_teams:
            want_teams.setdefault(backup, have_teams[backup])  # more than Write already: kept as it is
        for slug, lvl in sorted(want_teams.items()):
            if have_teams.get(slug) != lvl:
                was = f" (now {WORD.get(have_teams[slug], have_teams[slug])})" if slug in have_teams else ""
                out.steps.append(
                    Step(
                        f"Give `{slug}` {WORD[lvl]} on `{r}`{was}",
                        "PUT",
                        path("orgs", org, "teams", slug, "repos", org, r),
                        {"permission": lvl},
                    )
                )
                if slug == backup and r in special:
                    guard[r] = out.steps[-1].description  # removals here only once the backup team has access
        if r in special and r not in managed:
            if not backup or backup not in now.teams or not now.teams[backup].members:
                out.notes.append(
                    f"Nothing is removed from `{r}`: the backup team `{backup}` does not exist or has nobody in "
                    "it, and it must keep access."
                )
                unguarded.add(r)
                continue
            if now.owners:
                out.notes.append(
                    f"Org owners have Admin on `{r}` whatever its teams: "
                    f"{', '.join('@' + o for o in sorted(now.owners))}."
                )
            if now.base_permission and now.base_permission != "none":
                out.notes.append(f"The org's base permission gives every member {now.base_permission} on `{r}`.")
        additive = modes.get(r) == "additive" and r not in special
        for slug, lvl in sorted(have_teams.items()):
            if slug in want_teams:
                continue
            if slug in teams_d and any(a in want_teams for a in ancestors(slug)):
                continue  # access inherited from a parent team, which is declared
            if inherited(slug, lvl, have_teams):
                continue  # a child team listed with its parent's access: removing it would change nothing
            if slug in keep:
                out.notes.append(f"`{slug}` keeps {WORD.get(lvl, lvl)} on `{r}` (keep_teams in config.yaml).")
                continue
            desc = f"Remove `{slug}` from `{r}` (now {WORD.get(lvl, lvl)}; not in any file)"
            step = Step(desc, "DELETE", path("orgs", org, "teams", slug, "repos", org, r), needs=guard.get(r))
            remove(desc, step, additive)

    # Direct grants: only the outside collaborators in the files. None on the machinery's repositories.
    for r in sorted(managed | special):
        if r not in now.existing_repos or r not in now.direct:
            continue
        if r in unguarded:
            continue  # see the note above: nothing removed before the backup team is there
        additive = modes.get(r) == "additive" and r not in special
        for login, role in sorted(now.direct[r].items()):
            want_level = outside.get((r, login))
            if want_level is None:
                desc = f"Remove the direct grant of @{login} on `{r}` ({role})"
                step = Step(desc, "DELETE", path("repos", org, r, "collaborators", login), needs=guard.get(r))
                remove(desc, step, additive)
            elif role != {"pull": "read", "push": "write"}.get(want_level, want_level):
                out.steps.append(
                    Step(
                        f"Set @{login} to {WORD[want_level]} on `{r}`",
                        "PUT",
                        path("repos", org, r, "collaborators", login),
                        {"permission": want_level},
                    )
                )
        for login, inv in sorted(now.invites[r].items()):
            if (r, login) not in outside:
                desc = f"Cancel the invitation of @{login} to `{r}`"
                step = Step(desc, "DELETE", path("repos", org, r, "invitations", inv), needs=guard.get(r))
                remove(desc, step, additive)
        for (rr, login), lvl in sorted(outside.items()):
            if rr == r and login not in now.direct[r] and login not in now.invites[r]:
                out.steps.append(
                    Step(
                        f"Invite outside collaborator @{login} to `{r}` with {WORD[lvl]}",
                        "PUT",
                        path("repos", org, r, "collaborators", login),
                        {"permission": lvl},
                    )
                )

    if out.held:
        out.notes.append(
            "Additive mode: the removals listed under *Held* happen only after the product switches to `mode: enforce`."
        )
    return out


def run_step(gh: GitHubClient, step: Step, team_ids: dict[str, int]) -> None:
    """Make one change. Raises GitHubError when GitHub refuses it."""
    body = dict(step.body) if step.body is not None else None
    if step.parent_team is not None:
        if step.parent_team not in team_ids:  # e.g. creating the parent failed earlier in this run
            raise GitHubError(step.method, step.path, 0, f"team `{step.parent_team}` does not exist")
        body = dict(body or {}, parent_team_id=team_ids[step.parent_team])
    data = gh.request(step.method, step.path, body).data
    if step.creates_team:
        team_ids[step.creates_team] = data["id"]


def without(the_plan: Plan, products: set[str], files: Files) -> Plan:
    """The plan without the steps that change any of `products`: a refusal holds back that product only."""
    if not products:
        return the_plan
    keep = [s for s in the_plan.steps if not products_of(s, files) & products]
    return Plan(
        keep,
        the_plan.notes,
        the_plan.held,
        the_plan.team_ids,
        the_plan.refused,
        the_plan.refused_products,
        the_plan.blockers,
    )


@dataclass
class Applied:
    done: list[str]  # descriptions of the changes made
    failed: list[str]  # "description: error" for each change GitHub refused
    failed_steps: list[Step]


def apply(
    gh: GitHubClient,
    the_plan: Plan,
    log: Callable[[str], None] = print,
    created: Callable[[str], None] | None = None,
) -> Applied:
    """Make every change in the plan, carrying on past failures. A step whose `needs` did not work is skipped,
    as a failure. `created` is told each team this run creates, as soon as it exists."""
    out = Applied([], [], [])
    team_ids = dict(the_plan.team_ids)
    worked: set[str] = set()
    for step in the_plan.steps:
        if step.needs is not None and step.needs not in worked:
            out.failed.append(f"{step.description}: skipped, as `{step.needs}` did not work")
            out.failed_steps.append(step)
            log(f"SKIPPED: {step.description}: `{step.needs}` did not work")
            continue
        try:
            run_step(gh, step, team_ids)
            worked.add(step.description)
            out.done.append(step.description)
            log(f"done: {step.description}")
            if step.creates_team and created:
                created(step.creates_team)
        except GitHubError as err:
            out.failed.append(f"{step.description}: {err}")
            out.failed_steps.append(step)
            log(f"FAILED: {step.description}: {err}")
    return out


def products_of(step: Step, files: Files) -> set[str]:
    """The products a step changes: the product of its team or of its repository. Empty for the machinery's own
    teams and repositories (the all-members team, the request and access repositories)."""
    team_of = {t: str(d.get("product")) for d in files.values() for t in d.get("teams") or {}}
    repo_of: dict[str, str] = {}
    for d in files.values():
        for t in (d.get("teams") or {}).values():
            repo_of.update(dict.fromkeys(map(str, (t or {}).get("repositories") or []), str(d.get("product"))))
        for oc in d.get("outside_collaborators") or []:
            repo_of[str(oc.get("repository"))] = str(d.get("product"))
    seg = [urllib.parse.unquote(x) for x in step.path.split("/")]
    names: list[str] = []
    if len(seg) > 3 and seg[1] == "orgs" and seg[3] == "teams":
        names.append(team_of.get(seg[4] if len(seg) > 4 else str((step.body or {}).get("name")), ""))
        if len(seg) > 7 and seg[5] == "repos":
            names.append(repo_of.get(seg[7], ""))
    elif len(seg) > 3 and seg[1] == "repos":
        names.append(repo_of.get(seg[3], ""))
    return {n for n in names if n}


def markdown(steps: list[str], notes: list[str], title: str, held: list[str] | tuple[str, ...] = ()) -> str:
    lines = [title, ""]
    lines += [f"- {d}" for d in steps] or ["Nothing: GitHub already matches the files."]
    if held:
        lines += ["", "**Held (additive mode): what `mode: enforce` would remove**", ""] + [f"- {h}" for h in held]
    if notes:
        lines += ["", "**Notes**", ""] + [f"- {n}" for n in notes]
    return "\n".join(lines)
