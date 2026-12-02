"""What GitHub looks like now, for the parts the files manage.

Only what the plan needs is read:
- the org's members and owners (two paginated lists);
- the teams the files declare, with their members, in batched GraphQL queries (25 teams a query, more
  pages only for teams with over 100 members) instead of one query per team in the org;
- which of the repositories the files name exist, in batched GraphQL queries, instead of listing every
  repository in the org;
- the org's base permission (one call), for a note on the machinery's repositories;
- for each of those repositories: its teams, its direct collaborators and its invitations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .github import GitHubClient, path

TEAM_BATCH = 25
REPO_BATCH = 50

TEAM_FIELDS = """databaseId slug parentTeam { slug }
    members(first: 100, membership: IMMEDIATE%s) { pageInfo { hasNextPage endCursor } edges { role node { login } } }"""


@dataclass
class TeamState:
    id: int
    parent: str | None
    members: dict[str, str]  # login -> MEMBER or MAINTAINER


@dataclass
class OrgState:
    members: set[str] = field(default_factory=set)
    owners: set[str] = field(default_factory=set)
    teams: dict[str, TeamState] = field(default_factory=dict)  # only the teams asked for that exist
    existing_repos: set[str] = field(default_factory=set)  # only the repositories asked for that exist
    repos: dict[str, dict[str, str]] = field(default_factory=dict)  # repo -> {team slug: permission}
    direct: dict[str, dict[str, str]] = field(default_factory=dict)  # managed repo -> {login: role_name}
    invites: dict[str, dict[str, int]] = field(default_factory=dict)  # managed repo -> {login: invitation id}
    base_permission: str | None = None  # the org's base permission for members, when the token may read it
    parents: dict[str, str | None] = field(default_factory=dict)  # any team listed on a repository -> its parent


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def fetch_teams(gh: GitHubClient, org: str, slugs: list[str]) -> dict[str, TeamState]:
    """The teams among `slugs` that exist, with their direct (immediate) members and roles."""
    out: dict[str, TeamState] = {}
    for chunk in _chunks(sorted(set(slugs)), TEAM_BATCH):
        params = ", ".join(f"$s{i}: String!" for i in range(len(chunk)))
        body = "\n".join(f"t{i}: team(slug: $s{i}) {{ {TEAM_FIELDS % ''} }}" for i in range(len(chunk)))
        query = f"query($org: String!, {params}) {{ organization(login: $org) {{\n{body}\n}} }}"
        variables: dict[str, Any] = {"org": org, **{f"s{i}": s for i, s in enumerate(chunk)}}
        found = gh.graphql(query, variables)["organization"]
        for i, slug in enumerate(chunk):
            team = found.get(f"t{i}")
            if team is None:
                continue
            members = {e["node"]["login"].lower(): e["role"] for e in team["members"]["edges"]}
            page = team["members"]["pageInfo"]
            while page["hasNextPage"]:
                more = _members_page(gh, org, slug, page["endCursor"])
                members.update({e["node"]["login"].lower(): e["role"] for e in more["edges"]})
                page = more["pageInfo"]
            out[slug] = TeamState(team["databaseId"], (team.get("parentTeam") or {}).get("slug"), members)
    return out


def _members_page(gh: GitHubClient, org: str, slug: str, after: str) -> dict[str, Any]:
    query = (
        "query($org: String!, $slug: String!, $after: String) { organization(login: $org) {\n"
        f"team(slug: $slug) {{ {TEAM_FIELDS % ', after: $after'} }}\n}} }}"
    )
    members: dict[str, Any] = gh.graphql(query, {"org": org, "slug": slug, "after": after})["organization"]["team"][
        "members"
    ]
    return members


def existing_repos(gh: GitHubClient, org: str, names: list[str]) -> set[str]:
    """The names among `names` that are repositories of `org` this token can see, spelled exactly so."""
    out: set[str] = set()
    for chunk in _chunks(sorted(set(names)), REPO_BATCH):
        params = ", ".join(f"$r{i}: String!" for i in range(len(chunk)))
        body = "\n".join(f"r{i}: repository(owner: $org, name: $r{i}) {{ name }}" for i in range(len(chunk)))
        variables: dict[str, Any] = {"org": org, **{f"r{i}": r for i, r in enumerate(chunk)}}
        found = gh.graphql(f"query($org: String!, {params}) {{\n{body}\n}}", variables, missing_ok=True)
        for i, name in enumerate(chunk):
            # GraphQL finds a repository whatever the case; the old org listing compared names exactly.
            if (found.get(f"r{i}") or {}).get("name") == name:
                out.add(name)
    return out


def current(cfg: dict[str, Any], managed: set[str], team_slugs: list[str], gh: GitHubClient) -> OrgState:
    """What GitHub looks like now, for the teams and repositories the files manage."""
    org = cfg["org"]
    now = OrgState(
        members={m["login"].lower() for m in gh.paginate(path("orgs", org, "members"))},
        owners={m["login"].lower() for m in gh.paginate(path("orgs", org, "members") + "?role=admin")},
    )
    org_data = gh.get(path("orgs", org), ok=(403, 404)) or {}
    now.base_permission = org_data.get("default_repository_permission")
    now.teams = fetch_teams(gh, org, team_slugs)
    wanted = sorted(managed | {cfg["request_repo"], cfg.get("access_repo") or cfg["request_repo"]})
    now.existing_repos = existing_repos(gh, org, wanted)
    for r in wanted:
        if r not in now.existing_repos:
            continue
        listed = gh.paginate(path("repos", org, r, "teams"))
        now.repos[r] = {t["slug"]: t["permission"] for t in listed}
        now.parents.update({t["slug"]: (t.get("parent") or {}).get("slug") for t in listed})
        # Managed repositories and the machinery's: the only direct grants are the files' outside collaborators.
        now.direct[r] = {
            c["login"].lower(): c["role_name"]
            for c in gh.paginate(path("repos", org, r, "collaborators") + "?affiliation=direct")
        }
        now.invites[r] = {
            i["invitee"]["login"].lower(): i["id"]
            for i in gh.paginate(path("repos", org, r, "invitations"))
            if i.get("invitee")
        }
    return now
