"""An in-memory GitHub for the tests: the REST and GraphQL calls the scripts make, nothing more.

It answers at the HTTP level (method, URL, JSON body), so the real client's pagination, retries and
error handling run in the tests too. Writes change the state, so `apply` then `plan` can be tested.
Every request is recorded in `calls`.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

API = "https://api.github.com"


@dataclass
class Call:
    method: str
    path: str  # path and query, without the host
    body: Any
    token: str


@dataclass
class Team:
    id: int
    parent: str | None = None
    members: dict[str, str] = field(default_factory=dict)  # login -> MEMBER or MAINTAINER


@dataclass
class Repo:
    teams: dict[str, str] = field(default_factory=dict)  # slug -> pull, triage, push, maintain, admin
    direct: dict[str, str] = field(default_factory=dict)  # login -> role_name
    outside: set[str] = field(default_factory=set)  # logins that are outside collaborators
    invites: dict[str, int] = field(default_factory=dict)  # login -> invitation id


@dataclass
class Pull:
    number: int
    user: str
    user_type: str = "User"
    body: str = ""
    head_sha: str = "headsha"
    merged_at: str | None = None
    files: list[str] = field(default_factory=list)
    commits: list[dict[str, Any]] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    requested: list[str] = field(default_factory=list)
    head_ref: str = ""
    state: str = "open"
    title: str = ""
    merge_sha: str | None = None
    head_repo: str | None = None  # owner/name of the head branch's repository; None: the same repository
    request_author: str | None = None  # opens issue N of access-requests for a `request-N` branch
    updated_at: str = "2026-01-01T00:00:00Z"
    base_ref: str = "main"
    closed_by: str | None = None
    linked: bool = True  # the App's comment on that issue names this pull request, as the bot leaves it

    def json(self, repo: str, org: str) -> dict[str, Any]:
        return {
            "number": self.number,
            "user": {"login": self.user, "type": self.user_type},
            "body": self.body,
            "head": {
                "sha": self.head_sha,
                "ref": self.head_ref,
                "repo": {"full_name": self.head_repo or f"{org}/{repo}"},
            },
            "base": {"ref": self.base_ref, "repo": {"full_name": f"{org}/{repo}"}},
            "merged_at": self.merged_at,
            "merge_commit_sha": self.merge_sha,
            "html_url": f"https://github.com/{org}/{repo}/pull/{self.number}",
            "title": self.title,
            "state": self.state,
            "updated_at": self.updated_at,
        }


class FakeGitHub:
    """The state of one org, and a handler for the API calls the scripts make."""

    def __init__(self, org: str = "test-org") -> None:
        self.org = org
        self.members: set[str] = set()
        self.owners: set[str] = set()
        self.teams: dict[str, Team] = {}
        self.repos: dict[str, Repo] = {}
        self.pulls: dict[tuple[str, int], Pull] = {}
        self.comments: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.commit_pulls: dict[tuple[str, str], list[int]] = {}
        self.issues: dict[tuple[str, int], dict[str, Any]] = {}
        self.statuses: list[dict[str, Any]] = []
        self.users: dict[str, int] = {}
        self.calls: list[Call] = []
        self.fail: dict[tuple[str, str], list[int]] = {}  # (method, path) -> statuses to answer first
        self.rate_limit_headers: dict[str, str] = {}
        self.base_permission = "read"
        self.tags: dict[str, str] = {}  # tag name -> commit SHA, in the access repository
        self.git_objects: dict[str, dict[str, Any]] = {}  # sha -> tree, commit or annotated tag, in the access repo
        self.tag_objects: dict[str, str] = {}  # tag name -> annotated tag object sha, when the tag is annotated
        self.bootstrapped = True  # helpers.run: the org was set up by applying the repository's first commit
        self._next_id = 1000

    # ------------------------------------------------------------ helpers for building a state

    def new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def add_team(self, slug: str, parent: str | None = None, members: dict[str, str] | None = None) -> Team:
        team = Team(self.new_id(), parent, dict(members or {}))
        self.teams[slug] = team
        return team

    def add_repo(self, name: str, **kw: Any) -> Repo:
        self.repos[name] = Repo(**kw)
        return self.repos[name]

    def add_pull(self, repo: str, pull: Pull) -> Pull:
        self.pulls[(repo, pull.number)] = pull
        m = re.fullmatch(r"request-(\d+)", pull.head_ref)
        if pull.request_author and m:
            self.add_issue("access-requests", int(m.group(1)), pull.request_author)
            if pull.linked and pull.user_type == "Bot":
                url = pull.json(repo, self.org)["html_url"]
                self.comments.setdefault(("access-requests", int(m.group(1))), []).append(
                    {"id": self.new_id(), "body": f"Pull request opened: {url}\n", "user": {"login": pull.user}}
                )
        return pull

    def add_issue(self, repo: str, n: int, author: str, labels: tuple[str, ...] = ("access-request",)) -> None:
        issue = self.issues.setdefault((repo, n), {})
        issue.update(number=n, user={"login": author, "type": "User"}, state="open")
        issue.setdefault("labels", list(labels))

    def writes(self) -> list[Call]:
        return [c for c in self.calls if c.method != "GET" and c.path != "/graphql"]

    # ------------------------------------------------------------ the HTTP surface

    def handle(self, method: str, url: str, body: Any, token: str) -> tuple[int, dict[str, str], Any]:
        """Answer one request: (status, headers, JSON data or None)."""
        parts = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(parts.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        full = parts.path + (f"?{parts.query}" if parts.query else "")
        self.calls.append(Call(method, full, body, token))
        queued = self.fail.get((method, path))
        if queued:
            status = queued.pop(0)
            return status, {}, {"message": f"injected {status}"}
        if path == "/graphql":
            return self._graphql(body)
        for pattern, name in ROUTES:
            m = re.fullmatch(pattern, path)
            if m and name.split("_", 1)[0] == method.lower():
                result: tuple[int, Any] = getattr(self, name)(*m.groups(), body=body, query=query)
                status, data = result
                if isinstance(data, Page):
                    return self._paginate(parts.path, query, data.items)
                return status, dict(self.rate_limit_headers), data
        return 404, {}, {"message": "Not Found"}

    def __call__(self, request: Any) -> Any:
        """The transport the real client calls."""
        from ghaccess.github import HttpResponse

        body = json.loads(request.body) if request.body else None
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        status, headers, data = self.handle(request.method, request.url, body, token)
        raw = json.dumps(data).encode() if data is not None else b""
        return HttpResponse(status, {k.lower(): v for k, v in headers.items()}, raw)

    def _paginate(self, path: str, query: dict[str, str], items: list[Any]) -> tuple[int, dict[str, str], Any]:
        per = int(query.get("per_page", "30"))
        page = int(query.get("page", "1"))
        chunk = items[(page - 1) * per : page * per]
        headers = dict(self.rate_limit_headers)
        if page * per < len(items):
            nxt = dict(query, page=str(page + 1))
            headers["Link"] = f'<{API}{path}?{urllib.parse.urlencode(nxt)}>; rel="next"'
        return 200, headers, chunk

    # ------------------------------------------------------------ GraphQL

    def _team_json(self, slug: str, first: int, after: str | None) -> dict[str, Any] | None:
        t = self.teams.get(slug)
        if t is None:
            return None
        logins = sorted(t.members)
        start = int(after) if after else 0
        page = logins[start : start + first]
        end = start + len(page)
        return {
            "databaseId": t.id,
            "slug": slug,
            "parentTeam": {"slug": t.parent} if t.parent else None,
            "members": {
                "pageInfo": {"hasNextPage": end < len(logins), "endCursor": str(end)},
                "edges": [{"role": t.members[m], "node": {"login": m}} for m in page],
            },
        }

    def _graphql(self, body: Any) -> tuple[int, dict[str, str], Any]:
        query: str = body["query"]
        var: dict[str, Any] = body.get("variables") or {}
        errors: list[dict[str, Any]] = []
        first_m = re.search(r"members\(first: (\d+)", query)
        first = int(first_m.group(1)) if first_m else 100
        after = var.get("after")
        teams = re.findall(r"(?:(\w+): )?team\(slug: \$(\w+)\)", query)
        if teams:
            org: dict[str, Any] = {}
            for alias, v in teams:
                org[alias or "team"] = self._team_json(var[v], first, after)
            return 200, {}, {"data": {"organization": org}}
        repos = re.findall(r"(\w+): repository\(owner: \$org, name: \$(\w+)\)", query)
        if repos:
            data: dict[str, Any] = {}
            for alias, v in repos:
                name = var[v]
                found = next((r for r in self.repos if r.lower() == name.lower()), None)
                data[alias] = {"name": found} if found else None
                if not found:
                    errors.append({"type": "NOT_FOUND", "path": [alias], "message": f"Could not resolve {name}"})
            out: dict[str, Any] = {"data": data}
            if errors:
                out["errors"] = errors
            return 200, {}, out
        return 200, {}, {"errors": [{"message": "unknown query"}]}

    # ------------------------------------------------------------ REST: org, teams, members

    def get_org(self, org: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return 200, {"login": org, "default_repository_permission": self.base_permission}

    def get_org_members(self, org: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        who = self.owners if query.get("role") == "admin" else self.members
        return 200, Page([{"login": m} for m in sorted(who)])

    def get_org_member(self, org: str, login: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return (204, None) if login in self.members else (404, {"message": "Not Found"})

    def get_org_repos(self, org: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return 200, Page([{"name": r} for r in sorted(self.repos)])

    def get_org_teams(self, org: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return 200, Page(
            [
                {"slug": s, "id": t.id, "parent": {"slug": t.parent} if t.parent else None}
                for s, t in sorted(self.teams.items())
            ]
        )

    def post_org_teams(self, org: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        parent = next((s for s, t in self.teams.items() if t.id == body.get("parent_team_id")), None)
        if body.get("parent_team_id") is not None and parent is None:
            return 422, {"message": "parent not found"}
        team = self.add_team(body["name"], parent)
        return 201, {"id": team.id, "slug": body["name"]}

    def patch_team(self, org: str, slug: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        pid = body.get("parent_team_id")
        self.teams[slug].parent = next((s for s, t in self.teams.items() if t.id == pid), None)
        return 200, {"slug": slug}

    def _descendants(self, slug: str) -> list[str]:
        out = [slug]
        for s, t in self.teams.items():
            if t.parent == slug:
                out += self._descendants(s)
        return out

    def get_team_members(self, org: str, slug: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        if slug not in self.teams:
            return 404, {"message": "Not Found"}
        logins: set[str] = set()
        for s in self._descendants(slug):
            logins |= set(self.teams[s].members)
        return 200, Page([{"login": m} for m in sorted(logins)])

    def get_membership(self, org: str, slug: str, login: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        t = self.teams.get(slug)
        if not t or login not in t.members:
            return 404, {"message": "Not Found"}
        return 200, {"state": "active", "role": t.members[login].lower()}

    def put_membership(self, org: str, slug: str, login: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        if slug not in self.teams:
            return 404, {"message": "Not Found"}
        self.teams[slug].members[login] = "MAINTAINER" if body.get("role") == "maintainer" else "MEMBER"
        return 200, {"state": "active"}

    def delete_membership(
        self, org: str, slug: str, login: str, *, body: Any, query: dict[str, str]
    ) -> tuple[int, Any]:
        self.teams[slug].members.pop(login, None)
        return 204, None

    def put_team_repo(
        self, org: str, slug: str, owner: str, repo: str, *, body: Any, query: dict[str, str]
    ) -> tuple[int, Any]:
        if slug not in self.teams or repo not in self.repos:
            return 404, {"message": "Not Found"}
        self.repos[repo].teams[slug] = body["permission"]
        return 204, None

    def delete_team_repo(
        self, org: str, slug: str, owner: str, repo: str, *, body: Any, query: dict[str, str]
    ) -> tuple[int, Any]:
        self.repos[repo].teams.pop(slug, None)
        return 204, None

    def get_user(self, login: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return (200, {"id": self.users[login], "login": login}) if login in self.users else (404, None)

    # ------------------------------------------------------------ REST: repositories

    def get_repo_teams(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        if repo not in self.repos:
            return 404, {"message": "Not Found"}
        return 200, Page(
            [
                {"slug": s, "permission": p, "parent": self._parent_json(s)}
                for s, p in sorted(self.repos[repo].teams.items())
            ]
        )

    def _parent_json(self, slug: str) -> dict[str, Any] | None:
        parent = self.teams[slug].parent if slug in self.teams else None
        return {"slug": parent} if parent else None

    def get_collaborators(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        r = self.repos[repo]
        who = sorted(r.outside) if query.get("affiliation") == "outside" else sorted(r.direct)
        return 200, Page([{"login": login, "role_name": r.direct.get(login, "read")} for login in who])

    def put_collaborator(
        self, owner: str, repo: str, login: str, *, body: Any, query: dict[str, str]
    ) -> tuple[int, Any]:
        r = self.repos[repo]
        role = {"pull": "read", "push": "write"}.get(body["permission"], body["permission"])
        if login in r.direct or login in self.members:
            r.direct[login] = role
            return 204, None
        r.invites[login] = self.new_id()
        return 201, {"id": r.invites[login]}

    def delete_collaborator(
        self, owner: str, repo: str, login: str, *, body: Any, query: dict[str, str]
    ) -> tuple[int, Any]:
        self.repos[repo].direct.pop(login, None)
        self.repos[repo].outside.discard(login)
        return 204, None

    def get_invitations(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        r = self.repos[repo]
        return 200, Page(
            [{"id": i, "invitee": {"login": login}, "permissions": "write"} for login, i in sorted(r.invites.items())]
        )

    def delete_invitation(
        self, owner: str, repo: str, inv: str, *, body: Any, query: dict[str, str]
    ) -> tuple[int, Any]:
        r = self.repos[repo]
        r.invites = {k: v for k, v in r.invites.items() if str(v) != inv}
        return 204, None

    # ------------------------------------------------------------ REST: pull requests, issues, statuses

    def _pull(self, repo: str, n: str) -> Pull | None:
        return self.pulls.get((repo, int(n)))

    def get_pull(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        p = self._pull(repo, n)
        return (200, p.json(repo, self.org)) if p else (404, {"message": "Not Found"})

    def get_pulls(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        head = query.get("head", "").split(":", 1)[-1]
        found = [
            p.json(repo, self.org)
            for (r, _), p in sorted(self.pulls.items(), reverse=query.get("direction") == "desc")
            if r == repo and (p.head_ref == head or "head" not in query) and p.state == query.get("state", "open")
        ]
        per, page = int(query.get("per_page", "30")), int(query.get("page", "1"))
        return 200, found[(page - 1) * per : page * per]

    def get_issues(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        want = set(filter(None, query.get("labels", "").split(",")))
        return 200, Page(
            [
                dict(i, labels=[{"name": x} for x in i.get("labels", [])])
                for (r, _), i in sorted(self.issues.items())
                if r == repo
                and "user" in i
                and i.get("state") == query.get("state", "open")
                and want <= set(i.get("labels", []))
            ]
        )

    def post_pulls(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        n = 1 + max([k[1] for k in self.pulls if k[0] == repo] or [0])
        p = self.add_pull(repo, Pull(n, "bot[bot]", "Bot", body["body"], head_ref=body["head"], title=body["title"]))
        return 201, p.json(repo, self.org)

    def patch_pull(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        p = self._pull(repo, n)
        assert p
        p.title, p.body = body.get("title", p.title), body.get("body", p.body)
        p.state = body.get("state", p.state)
        return 200, p.json(repo, self.org)

    def get_pull_files(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        p = self._pull(repo, n)
        assert p
        return 200, Page([{"filename": f} for f in p.files])

    def get_pull_commits(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        p = self._pull(repo, n)
        assert p
        return 200, Page(p.commits)

    def get_pull_reviews(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        p = self._pull(repo, n)
        assert p
        return 200, Page(p.reviews)

    def get_requested(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        p = self._pull(repo, n)
        assert p
        return 200, {"users": [{"login": u} for u in p.requested], "teams": []}

    def post_requested(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        p = self._pull(repo, n)
        assert p
        if p.user in body["reviewers"]:
            return 422, {"message": "Review cannot be requested from pull request author."}
        p.requested += body["reviewers"]
        return 201, p.json(repo, self.org)

    def get_comments(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return 200, Page(self.comments.get((repo, int(n)), []))

    def post_comment(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        c = {
            "id": self.new_id(),
            "body": body["body"],
            "user": {"login": "bot[bot]", "type": "Bot"},
            "created_at": "2026-01-01T00:00:00Z",
        }
        self.comments.setdefault((repo, int(n)), []).append(c)
        return 201, c

    def patch_comment(self, owner: str, repo: str, cid: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        for cs in self.comments.values():
            for c in cs:
                if str(c["id"]) == cid:
                    c["body"] = body["body"]
                    return 200, c
        return 404, {"message": "Not Found"}

    def put_labels(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        self.issues.setdefault((repo, int(n)), {})["labels"] = body["labels"]
        return 200, [{"name": x} for x in body["labels"]]

    def get_issue(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        pull = self.pulls.get((repo, int(n)))
        if pull is not None:  # a pull request is an issue too
            closer = {"login": pull.closed_by} if pull.closed_by else None
            return 200, {"number": pull.number, "pull_request": {}, "closed_by": closer}
        issue = self.issues.get((repo, int(n)))
        if not issue or "user" not in issue:
            return 404, {"message": "Not Found"}
        return 200, dict(issue, labels=[{"name": x} for x in issue.get("labels", [])])

    def patch_issue(self, owner: str, repo: str, n: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        self.issues.setdefault((repo, int(n)), {}).update(body)
        return 200, {"number": int(n)}

    def post_status(self, owner: str, repo: str, sha: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        self.statuses.append(dict(body, sha=sha))
        return 201, body

    def get_tag(self, owner: str, repo: str, name: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        if name in self.tag_objects:
            return 200, {"ref": f"refs/tags/{name}", "object": {"sha": self.tag_objects[name], "type": "tag"}}
        if name not in self.tags:
            return 404, {"message": "Not Found"}
        return 200, {"ref": f"refs/tags/{name}", "object": {"sha": self.tags[name], "type": "commit"}}

    def get_tag_object(self, owner: str, repo: str, sha: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        obj = self.git_objects.get(sha)
        return (200, obj) if obj else (404, {"message": "Not Found"})

    def _new_object(self, kind: str, data: dict[str, Any]) -> str:
        sha = f"{len(self.git_objects) + 1:040x}"
        self.git_objects[sha] = dict(data, kind=kind, sha=sha)
        return sha

    def post_tree(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return 201, {"sha": self._new_object("tree", body)}

    def post_git_commit(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        assert self.git_objects[body["tree"]]["kind"] == "tree"
        return 201, {"sha": self._new_object("commit", body)}

    def get_contents(self, owner: str, repo: str, file: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        import base64

        commit = self.git_objects.get(query.get("ref", ""))
        if not commit or commit["kind"] != "commit":
            return 404, {"message": "Not Found"}
        for e in self.git_objects[commit["tree"]]["tree"]:
            if e["path"] == file:
                return 200, {"content": base64.b64encode(e["content"].encode()).decode(), "encoding": "base64"}
        return 404, {"message": "Not Found"}

    def managed(self) -> list[str]:
        """The teams recorded on the tag `access-managed`."""
        commit = self.git_objects[self.tags["access-managed"]]
        [entry] = self.git_objects[commit["tree"]]["tree"]
        teams: list[str] = json.loads(entry["content"])["teams"]
        return teams

    def patch_tag(self, owner: str, repo: str, name: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        if name not in self.tags:
            return 422, {"message": "Reference does not exist"}
        self.tags[name] = body["sha"]
        return 200, {"ref": f"refs/tags/{name}"}

    def post_ref(self, owner: str, repo: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        name = body["ref"].removeprefix("refs/tags/")
        if name in self.tags or not body["ref"].startswith("refs/tags/"):
            return 422, {"message": "Reference already exists"}
        self.tags[name] = body["sha"]
        return 201, {"ref": body["ref"]}

    def get_commit_pulls(self, owner: str, repo: str, sha: str, *, body: Any, query: dict[str, str]) -> tuple[int, Any]:
        return 200, [self.pulls[(repo, n)].json(repo, self.org) for n in self.commit_pulls.get((repo, sha), [])]


@dataclass
class Page:
    """A list answer that is paginated like GitHub's."""

    items: list[Any]


SEG = r"([^/]+)"
ROUTES: list[tuple[str, str]] = [
    (rf"/orgs/{SEG}", "get_org"),
    (rf"/orgs/{SEG}/members", "get_org_members"),
    (rf"/orgs/{SEG}/members/{SEG}", "get_org_member"),
    (rf"/orgs/{SEG}/repos", "get_org_repos"),
    (rf"/orgs/{SEG}/teams", "get_org_teams"),
    (rf"/orgs/{SEG}/teams", "post_org_teams"),
    (rf"/orgs/{SEG}/teams/{SEG}", "patch_team"),
    (rf"/orgs/{SEG}/teams/{SEG}/members", "get_team_members"),
    (rf"/orgs/{SEG}/teams/{SEG}/memberships/{SEG}", "get_membership"),
    (rf"/orgs/{SEG}/teams/{SEG}/memberships/{SEG}", "put_membership"),
    (rf"/orgs/{SEG}/teams/{SEG}/memberships/{SEG}", "delete_membership"),
    (rf"/orgs/{SEG}/teams/{SEG}/repos/{SEG}/{SEG}", "put_team_repo"),
    (rf"/orgs/{SEG}/teams/{SEG}/repos/{SEG}/{SEG}", "delete_team_repo"),
    (rf"/users/{SEG}", "get_user"),
    (rf"/repos/{SEG}/{SEG}/teams", "get_repo_teams"),
    (rf"/repos/{SEG}/{SEG}/collaborators", "get_collaborators"),
    (rf"/repos/{SEG}/{SEG}/collaborators/{SEG}", "put_collaborator"),
    (rf"/repos/{SEG}/{SEG}/collaborators/{SEG}", "delete_collaborator"),
    (rf"/repos/{SEG}/{SEG}/invitations", "get_invitations"),
    (rf"/repos/{SEG}/{SEG}/invitations/{SEG}", "delete_invitation"),
    (rf"/repos/{SEG}/{SEG}/pulls", "get_pulls"),
    (rf"/repos/{SEG}/{SEG}/pulls", "post_pulls"),
    (rf"/repos/{SEG}/{SEG}/pulls/(\d+)", "get_pull"),
    (rf"/repos/{SEG}/{SEG}/pulls/(\d+)", "patch_pull"),
    (rf"/repos/{SEG}/{SEG}/pulls/(\d+)/files", "get_pull_files"),
    (rf"/repos/{SEG}/{SEG}/pulls/(\d+)/commits", "get_pull_commits"),
    (rf"/repos/{SEG}/{SEG}/pulls/(\d+)/reviews", "get_pull_reviews"),
    (rf"/repos/{SEG}/{SEG}/pulls/(\d+)/requested_reviewers", "get_requested"),
    (rf"/repos/{SEG}/{SEG}/pulls/(\d+)/requested_reviewers", "post_requested"),
    (rf"/repos/{SEG}/{SEG}/issues/(\d+)/comments", "get_comments"),
    (rf"/repos/{SEG}/{SEG}/issues/(\d+)/comments", "post_comment"),
    (rf"/repos/{SEG}/{SEG}/issues/comments/(\d+)", "patch_comment"),
    (rf"/repos/{SEG}/{SEG}/issues/(\d+)/labels", "put_labels"),
    (rf"/repos/{SEG}/{SEG}/issues", "get_issues"),
    (rf"/repos/{SEG}/{SEG}/issues/(\d+)", "get_issue"),
    (rf"/repos/{SEG}/{SEG}/issues/(\d+)", "patch_issue"),
    (rf"/repos/{SEG}/{SEG}/statuses/{SEG}", "post_status"),
    (rf"/repos/{SEG}/{SEG}/commits/{SEG}/pulls", "get_commit_pulls"),
    (rf"/repos/{SEG}/{SEG}/git/ref/tags/{SEG}", "get_tag"),
    (rf"/repos/{SEG}/{SEG}/git/refs/tags/{SEG}", "patch_tag"),
    (rf"/repos/{SEG}/{SEG}/git/refs", "post_ref"),
    (rf"/repos/{SEG}/{SEG}/git/tags/{SEG}", "get_tag_object"),
    (rf"/repos/{SEG}/{SEG}/git/trees", "post_tree"),
    (rf"/repos/{SEG}/{SEG}/git/commits", "post_git_commit"),
    (rf"/repos/{SEG}/{SEG}/contents/(.+)", "get_contents"),
]
