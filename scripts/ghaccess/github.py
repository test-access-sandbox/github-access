"""A small GitHub REST and GraphQL client on the standard library.

One place for the token, headers, pagination, timeouts, retries and errors:

- 5xx answers and network errors are retried with exponential backoff, but only for methods that are safe
  to repeat: GET, HEAD, PUT, PATCH and DELETE, and POST only for GraphQL queries. Any other POST is sent
  once, because GitHub may have acted on it before failing, and a second try could post a comment twice.
- Rate limits (403/429 with `Retry-After` in seconds or as an HTTP date, `x-ratelimit-remaining: 0`, or
  GitHub's "secondary rate limit" message) are waited out for every method, POST included, as GitHub did
  not act on a rate-limited request, when the wait is short (MAX_WAIT), and reported clearly when it is not.
- At most MAX_RETRIES tries after the first, for either kind.
- Every failure is a `GitHubError`: method, path, HTTP status and the start of GitHub's answer. The token
  is never part of an error, a log line or `repr()`.

The network is reached through a `Transport`, so tests pass a fake GitHub instead.
"""

from __future__ import annotations

import email.utils
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

API_URL = "https://api.github.com"
USER_AGENT = "access-as-code"  # each repository's CLI passes its own
TIMEOUT = 30.0
MAX_RETRIES = 4
MAX_WAIT = 120.0  # seconds; a rate limit that resets later than this fails the run instead of stalling it
SAFE_TO_RETRY = frozenset({"GET", "HEAD", "PUT", "PATCH", "DELETE"})
NEXT_LINK = re.compile(r'<([^>]+)>; rel="next"')


class GitHubError(RuntimeError):
    """A request GitHub refused or that never got an answer. `status` is 0 for network errors."""

    def __init__(self, method: str, path: str, status: int, detail: str) -> None:
        self.method, self.path, self.status, self.detail = method, path, status, detail
        super().__init__(f"{method} {path}: HTTP {status} {detail}" if status else f"{method} {path}: {detail}")


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None
    timeout: float


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]  # names in lower case
    body: bytes


@dataclass(frozen=True)
class Response:
    """A decoded answer: `data` is the parsed JSON, or None when the body is empty or the status was allowed."""

    status: int
    data: Any
    headers: Mapping[str, str]


class Transport(Protocol):
    def __call__(self, request: HttpRequest) -> HttpResponse: ...


class _NoCrossHostAuth(urllib.request.HTTPRedirectHandler):
    """Follow redirects like urllib does, but never send the token to another host."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.remove_header("Authorization")
        return new


class UrllibTransport:
    """The real network, through urllib."""

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoCrossHostAuth())

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not request.url.startswith("https://"):
            raise ValueError(f"only https URLs are fetched: {request.url}")
        req = urllib.request.Request(  # noqa: S310 (https only, checked above)
            request.url, data=request.body, method=request.method, headers=dict(request.headers)
        )
        try:
            with self._opener.open(req, timeout=request.timeout) as resp:
                return HttpResponse(resp.status, _lower(resp.headers.items()), resp.read())
        except urllib.error.HTTPError as err:
            return HttpResponse(err.code, _lower(err.headers.items() if err.headers else []), err.read())


def _lower(items: Any) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in items}


def path(*segments: str | int) -> str:
    """An API path with every segment escaped: `path("repos", org, name)` -> `/repos/org/name`.

    Names come from files and pull requests, so none of them may add a `/`, `?` or `#` to the URL.
    """
    return "/" + "/".join(urllib.parse.quote(str(s), safe="") for s in segments)


class GitHubClient:
    """Calls the GitHub API with one token. Use `with_token` for a second identity."""

    def __init__(
        self,
        token: str,
        *,
        transport: Transport | None = None,
        api_url: str = API_URL,
        user_agent: str = USER_AGENT,
        timeout: float = TIMEOUT,
        max_retries: int = MAX_RETRIES,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._token = token
        self._transport: Transport = transport or UrllibTransport()
        self.api_url = api_url.rstrip("/")
        self.user_agent = user_agent
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self.requests = 0  # how many HTTP requests this client has sent, retries included

    def __repr__(self) -> str:
        return f"GitHubClient(api_url={self.api_url!r})"

    def with_token(self, token: str) -> GitHubClient:
        """The same client settings with another token, e.g. the workflow's own token for commit statuses."""
        return GitHubClient(
            token,
            transport=self._transport,
            api_url=self.api_url,
            user_agent=self.user_agent,
            timeout=self.timeout,
            max_retries=self.max_retries,
            sleep=self._sleep,
            clock=self._clock,
        )

    # ------------------------------------------------------------ requests

    def request(
        self,
        method: str,
        url: str,
        body: Any = None,
        *,
        ok: tuple[int, ...] = (),
        retry_post: bool = False,
    ) -> Response:
        """Send one request. A status in `ok` is not an error: it returns a Response with data None."""
        full = self._url(url)
        data = json.dumps(body).encode() if body is not None else None
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": self.user_agent,
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        retryable = method in SAFE_TO_RETRY or retry_post
        attempt = 0
        while True:
            self.requests += 1
            try:
                resp = self._transport(HttpRequest(method, full, headers, data, self.timeout))
            except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
                if retryable and attempt < self.max_retries:
                    self._sleep(2.0**attempt)
                    attempt += 1
                    continue
                raise GitHubError(method, url, 0, f"no answer: {err}") from None
            if resp.status < 300:
                return Response(resp.status, json.loads(resp.body) if resp.body else None, resp.headers)
            if resp.status in ok:
                return Response(resp.status, None, resp.headers)
            wait = self._wait(resp, attempt, retryable)
            if wait is None:
                raise GitHubError(method, url, resp.status, _detail(resp))
            self._sleep(wait)
            attempt += 1

    def _url(self, url: str) -> str:
        if url.startswith("/"):
            return self.api_url + url
        # Absolute URLs come only from GitHub's own `Link` headers. Never send the token anywhere else.
        if not url.startswith(self.api_url + "/"):
            raise GitHubError("GET", url, 0, "refusing a URL outside the GitHub API")
        return url

    def _wait(self, resp: HttpResponse, attempt: int, retryable: bool) -> float | None:
        """How long to wait before trying again, or None to give up."""
        if attempt >= self.max_retries:
            return None
        h = resp.headers
        if resp.status in (403, 429):
            if "retry-after" in h:
                wait = self._retry_after(h["retry-after"])
                if wait is None:
                    return None
            elif h.get("x-ratelimit-remaining") == "0" and "x-ratelimit-reset" in h:
                wait = max(0.0, float(h["x-ratelimit-reset"]) - self._clock()) + 1
            elif b"secondary rate limit" in resp.body.lower():
                wait = 60.0 * (attempt + 1)  # GitHub asks for at least a minute
            else:
                return None  # a real permission error
            return wait if wait <= MAX_WAIT else None
        if resp.status >= 500 and retryable:
            return 2.0**attempt
        return None

    def _retry_after(self, value: str) -> float | None:
        """`Retry-After` as seconds, or as an HTTP date (RFC 9110); None when it is neither."""
        value = value.strip()
        if value.isdigit():
            return float(value)
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        return max(0.0, when.timestamp() - self._clock())

    # ------------------------------------------------------------ helpers

    def get(self, url: str, *, ok: tuple[int, ...] = ()) -> Any:
        return self.request("GET", url, ok=ok).data

    def paginate(self, url: str) -> list[Any]:
        """Every item of a list endpoint, 100 per page, following GitHub's `Link: rel="next"`."""
        out: list[Any] = []
        nxt: str | None = url + ("&" if "?" in url else "?") + "per_page=100"
        while nxt:
            resp = self.request("GET", nxt)
            out += resp.data or []
            m = NEXT_LINK.search(resp.headers.get("link") or "")
            nxt = m.group(1) if m else None
        return out

    def graphql(self, query: str, variables: Mapping[str, Any], *, missing_ok: bool = False) -> dict[str, Any]:
        """Run a GraphQL query. With `missing_ok`, NOT_FOUND errors leave a null in the data instead of failing."""
        resp = self.request("POST", "/graphql", {"query": query, "variables": dict(variables)}, retry_post=True)
        data = resp.data or {}
        errors = data.get("errors") or []
        if errors and not (missing_ok and all(e.get("type") == "NOT_FOUND" for e in errors)):
            raise GitHubError("POST", "/graphql", resp.status, json.dumps(errors)[:300])
        result: dict[str, Any] = data.get("data") or {}
        return result


def _detail(resp: HttpResponse) -> str:
    return resp.body.decode(errors="replace")[:200]
