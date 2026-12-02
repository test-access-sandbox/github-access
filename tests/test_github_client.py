"""The GitHub client: pagination, retries, rate limits, errors, and never leaking the token."""

from __future__ import annotations

import json
import urllib.error

import pytest

from ghaccess.github import GitHubClient, GitHubError, HttpRequest, HttpResponse, path

from fake_github import FakeGitHub


class Scripted:
    """A transport that answers from a list, and records what it was asked."""

    def __init__(self, *answers: HttpResponse | Exception) -> None:
        self.answers = list(answers)
        self.seen: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.seen.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(data: object = None, status: int = 200, **headers: str) -> HttpResponse:
    return HttpResponse(status, {k.replace("_", "-"): v for k, v in headers.items()}, json.dumps(data).encode())


def err(status: int, message: str = "nope", **headers: str) -> HttpResponse:
    return HttpResponse(
        status, {k.replace("_", "-"): v for k, v in headers.items()}, json.dumps({"message": message}).encode()
    )


def client(t: Scripted, **kw: object) -> tuple[GitHubClient, list[float]]:
    waits: list[float] = []
    return GitHubClient("secret-token", transport=t, sleep=waits.append, clock=lambda: 1000.0, **kw), waits  # type: ignore[arg-type]


def test_headers_and_body() -> None:
    t = Scripted(ok({"id": 1}, 201))
    gh, _ = client(t)
    assert gh.request("POST", "/x", {"a": 1}).data == {"id": 1}
    req = t.seen[0]
    assert req.url == "https://api.github.com/x"
    assert req.headers["Authorization"] == "Bearer secret-token"
    assert req.headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert req.headers["Content-Type"] == "application/json"
    assert json.loads(req.body or b"") == {"a": 1}
    assert req.timeout == 30.0


def test_empty_body_is_none() -> None:
    gh, _ = client(Scripted(HttpResponse(204, {}, b"")))
    assert gh.request("DELETE", "/x").data is None


def test_pagination_follows_link_headers() -> None:
    gh = FakeGitHub()
    gh.members = {f"u{i:03d}" for i in range(250)}
    c = GitHubClient("t", transport=gh)
    got = c.paginate(path("orgs", "test-org", "members"))
    assert [m["login"] for m in got] == sorted(gh.members)
    assert [x.path for x in gh.calls] == [
        "/orgs/test-org/members?per_page=100",
        "/orgs/test-org/members?per_page=100&page=2",
        "/orgs/test-org/members?per_page=100&page=3",
    ]


def test_pagination_keeps_query() -> None:
    gh = FakeGitHub()
    gh.owners = {"a"}
    c = GitHubClient("t", transport=gh)
    assert c.paginate(path("orgs", "test-org", "members") + "?role=admin") == [{"login": "a"}]
    assert gh.calls[0].path == "/orgs/test-org/members?role=admin&per_page=100"


@pytest.mark.parametrize("method", ["GET", "PUT", "PATCH", "DELETE"])
def test_5xx_retried_with_backoff_for_safe_methods(method: str) -> None:
    t = Scripted(err(502), err(503), ok({"x": 1}))
    gh, waits = client(t)
    assert gh.request(method, "/x").data == {"x": 1}
    assert waits == [1.0, 2.0]
    assert gh.requests == 3


def test_5xx_not_retried_for_post() -> None:
    """A POST that failed may still have happened: retrying could post a comment twice."""
    gh, waits = client(Scripted(err(502)))
    with pytest.raises(GitHubError) as e:
        gh.request("POST", "/x", {"a": 1})
    assert e.value.status == 502
    assert waits == []


def test_graphql_queries_are_retried() -> None:
    gh, waits = client(Scripted(err(502), ok({"data": {"a": 1}})))
    assert gh.graphql("query { a }", {}) == {"a": 1}
    assert waits == [1.0]


def test_gives_up_after_max_retries() -> None:
    gh, waits = client(Scripted(*[err(500)] * 5))
    with pytest.raises(GitHubError, match="HTTP 500"):
        gh.request("GET", "/x")
    assert waits == [1.0, 2.0, 4.0, 8.0]


def test_network_errors_retried_then_reported() -> None:
    gh, waits = client(Scripted(urllib.error.URLError("down"), TimeoutError(), ok([])))
    assert gh.request("GET", "/x").data == []
    assert waits == [1.0, 2.0]
    gh, _ = client(Scripted(urllib.error.URLError("down")))
    with pytest.raises(GitHubError, match=r"^POST /x: no answer"):
        gh.request("POST", "/x", {})


def test_secondary_rate_limit_retry_after() -> None:
    gh, waits = client(Scripted(err(403, "You have exceeded a secondary rate limit", retry_after="7"), ok({})))
    gh.request("POST", "/x", {})  # rate limits are retried for every method: GitHub did not do the request
    assert waits == [7.0]


def test_secondary_rate_limit_without_header_waits_a_minute() -> None:
    gh, waits = client(Scripted(err(403, "You have exceeded a secondary rate limit"), ok({})))
    gh.request("GET", "/x")
    assert waits == [60.0]


def test_primary_rate_limit_waits_until_reset() -> None:
    gh, waits = client(
        Scripted(err(403, "API rate limit exceeded", x_ratelimit_remaining="0", x_ratelimit_reset="1030"), ok({}))
    )
    gh.request("GET", "/x")
    assert waits == [31.0]


def test_long_rate_limit_fails_instead_of_stalling() -> None:
    gh, waits = client(Scripted(err(429, "slow down", retry_after="3600")))
    with pytest.raises(GitHubError, match="HTTP 429"):
        gh.request("GET", "/x")
    assert waits == []


def test_permission_error_is_not_retried() -> None:
    gh, waits = client(Scripted(err(403, "Resource not accessible by integration")))
    with pytest.raises(GitHubError) as e:
        gh.request("PUT", "/x", {})
    assert waits == []
    assert str(e.value) == 'PUT /x: HTTP 403 {"message": "Resource not accessible by integration"}'


def test_allowed_status_returns_none() -> None:
    gh, _ = client(Scripted(err(422)))
    r = gh.request("POST", "/x", {}, ok=(422,))
    assert (r.status, r.data) == (422, None)


def test_token_never_in_errors_or_repr() -> None:
    gh, _ = client(Scripted(err(401, "Bad credentials")))
    with pytest.raises(GitHubError) as e:
        gh.get("/x")
    assert "secret-token" not in str(e.value)
    assert "secret-token" not in repr(gh)


def test_refuses_urls_outside_the_api() -> None:
    t = Scripted()
    gh, _ = client(t)
    with pytest.raises(GitHubError, match="outside the GitHub API"):
        gh.get("https://evil.example.com/x")
    with pytest.raises(GitHubError):
        gh.get("https://api.github.com.evil.example.com/x")
    assert t.seen == []


def test_graphql_errors() -> None:
    gh, _ = client(Scripted(ok({"errors": [{"type": "FORBIDDEN", "message": "no"}]})))
    with pytest.raises(GitHubError, match="FORBIDDEN"):
        gh.graphql("query { a }", {})
    gh, _ = client(Scripted(ok({"data": {"r0": None}, "errors": [{"type": "NOT_FOUND"}]})))
    assert gh.graphql("query { a }", {}, missing_ok=True) == {"r0": None}


def test_with_token_uses_the_other_token() -> None:
    t = Scripted(ok({}), ok({}))
    gh, _ = client(t)
    gh.with_token("status-token").request("POST", "/s", {})
    gh.request("POST", "/s", {})
    assert [r.headers["Authorization"] for r in t.seen] == ["Bearer status-token", "Bearer secret-token"]


@pytest.mark.parametrize(
    ("segments", "expected"),
    [
        (("repos", "org", "name"), "/repos/org/name"),
        (("repos", "org", "../x"), "/repos/org/..%2Fx"),
        (("orgs", "o", "teams", "a?b#c"), "/orgs/o/teams/a%3Fb%23c"),
        (("issues", 12), "/issues/12"),
        (("users", "bot[bot]"), "/users/bot%5Bbot%5D"),
    ],
)
def test_path_escapes_every_segment(segments: tuple[str, ...], expected: str) -> None:
    assert path(*segments) == expected


def test_retry_after_as_an_http_date() -> None:
    """RFC 9110 allows a date; the clock says 1000 seconds after the epoch, the date 45 seconds later."""
    gh, waits = client(Scripted(err(429, "slow down", retry_after="Thu, 01 Jan 1970 00:17:25 GMT"), ok({})))
    gh.request("GET", "/x")
    assert waits == [45.0]


def test_retry_after_in_the_past_or_unreadable() -> None:
    gh, waits = client(Scripted(err(429, "slow down", retry_after="Thu, 01 Jan 1970 00:00:01 GMT"), ok({})))
    gh.request("GET", "/x")
    assert waits == [0.0]
    gh, waits = client(Scripted(err(429, "slow down", retry_after="soon")))
    with pytest.raises(GitHubError, match="HTTP 429"):
        gh.request("GET", "/x")
    assert waits == []
