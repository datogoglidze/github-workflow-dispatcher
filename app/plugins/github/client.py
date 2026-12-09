from __future__ import annotations

import asyncio
import base64
import datetime
import email.utils
import logging
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx
import jwt

from app.core.dispatcher.limiter import TokenBucketRateLimiter
from app.core.errors import GitHubApiError, GitHubNotConfiguredError

_logger = logging.getLogger(__name__)

_GITHUB_API = "https://api.github.com"
_DEFAULT_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
_MAX_RETRIES = 3
_DEFAULT_TIMEOUT = 30.0
_DEFAULT_RETRY_AFTER = 60.0


@dataclass
class _TokenCache:
    token: str
    expires_at: float  # monotonic


@dataclass
class WorkflowDispatchResult:
    status_code: int
    body: str
    run_url: str | None = None


def _stringify_inputs(inputs: dict[str, Any] | None) -> dict[str, str]:
    """GitHub workflow inputs are strings. Drop nulls; booleans are true/false."""
    if not inputs:
        return {}
    converted: dict[str, str] = {}
    for key, value in inputs.items():
        if value is None:
            continue
        if isinstance(value, bool):
            converted[key] = "true" if value else "false"
        else:
            converted[key] = str(value)
    return converted


def _is_rate_limited(resp: httpx.Response) -> bool:
    """Return True if a GitHub response represents a primary/secondary rate limit."""
    if resp.status_code == 429:
        return True
    if resp.status_code == 403:
        if resp.headers.get("X-RateLimit-Remaining") == "0":
            return True
        if "Retry-After" in resp.headers:
            return True
    return False


def _parse_retry_after(
    resp: httpx.Response, default: float = _DEFAULT_RETRY_AFTER
) -> float:
    """Parse Retry-After (seconds or HTTP-date) or X-RateLimit-Reset safely."""
    raw = resp.headers.get("Retry-After")
    if raw is not None and raw.strip():
        stripped = raw.strip()
        try:
            return max(0.0, float(stripped))
        except ValueError:
            pass
        try:
            dt = email.utils.parsedate_to_datetime(stripped)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.UTC)
            return max(0.0, (dt - datetime.datetime.now(datetime.UTC)).total_seconds())
        except (TypeError, ValueError):
            return default

    reset_raw = resp.headers.get("X-RateLimit-Reset")
    if reset_raw is not None and reset_raw.strip():
        try:
            return max(0.0, float(reset_raw.strip()) - time.time())
        except ValueError:
            pass

    return default


@dataclass
class GitHubClient:
    app_id: str
    private_key: str = field(repr=False)
    org: str
    installation_id: int
    rate_limiter: TokenBucketRateLimiter
    timeout: float = _DEFAULT_TIMEOUT
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _owns_client: bool = field(default=False, init=False, repr=False)
    _token_cache: _TokenCache | None = field(default=None, init=False, repr=False)
    _token_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )
    _resolved_installation_id: int = field(default=0, init=False, repr=False)

    def _get_client(self) -> httpx.AsyncClient:
        if self.client is not None:
            return self.client
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=True,
            )
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        """Close the internally managed AsyncClient, if any."""
        if self._client is not None and self._owns_client:
            if not self._client.is_closed:
                await self._client.aclose()
            self._client = None
            self._owns_client = False

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        await self.aclose()

    def _check_configured(self) -> None:
        missing = []
        if not self.org:
            missing.append("github_org")
        if not self.app_id:
            missing.append("github_app_id")
        if not self.private_key:
            missing.append("github_app_private_key")
        if missing:
            raise GitHubNotConfiguredError(missing=missing)

    def _make_jwt(self) -> str:
        now = int(time.time())
        payload = {
            "iat": now - 60,
            "exp": now + 300,
            "iss": self.app_id,
        }
        key = self.private_key.replace("\\n", "\n")
        return jwt.encode(payload, key, algorithm="RS256")

    async def _get_installation_id(self) -> int:
        if self._resolved_installation_id:
            return self._resolved_installation_id
        if self.installation_id != 0:
            self._resolved_installation_id = self.installation_id
            return self.installation_id
        token = self._make_jwt()
        org_q = quote(self.org, safe="")
        resp = await self._get_client().get(
            f"{_GITHUB_API}/orgs/{org_q}/installation",
            headers={**_DEFAULT_HEADERS, "Authorization": f"Bearer {token}"},
        )
        if resp.status_code != 200:
            raise GitHubApiError(resp.status_code, resp.text)
        data = resp.json()
        self._resolved_installation_id = int(data["id"])
        return self._resolved_installation_id

    async def _get_access_token(self) -> str:
        now = time.monotonic()
        if self._token_cache and self._token_cache.expires_at > now:
            return self._token_cache.token

        async with self._token_lock:
            now = time.monotonic()
            if self._token_cache and self._token_cache.expires_at > now:
                return self._token_cache.token

            inst_id = await self._get_installation_id()
            jwt_token = self._make_jwt()
            resp = await self._get_client().post(
                f"{_GITHUB_API}/app/installations/{inst_id}/access_tokens",
                headers={**_DEFAULT_HEADERS, "Authorization": f"Bearer {jwt_token}"},
            )
            if resp.status_code not in (200, 201):
                raise GitHubApiError(resp.status_code, resp.text)

            data = resp.json()
            # Convert ISO 8601 expiry to a monotonic deadline with a 5-min buffer
            raw_expires = data.get("expires_at", "")
            try:
                dt = datetime.datetime.fromisoformat(raw_expires.replace("Z", "+00:00"))
                utc_now = datetime.datetime.now(datetime.UTC)
                ttl = (dt - utc_now).total_seconds() - 300  # 5-min buffer
            except Exception:
                ttl = 3300  # fallback: ~55 min

            self._token_cache = _TokenCache(
                token=data["token"],
                expires_at=time.monotonic() + max(ttl, 60),
            )
            return self._token_cache.token

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self._check_configured()
        http_client = self._get_client()
        for attempt in range(_MAX_RETRIES):
            await self.rate_limiter.acquire()
            token = await self._get_access_token()
            headers = {**_DEFAULT_HEADERS, "Authorization": f"Bearer {token}"}
            resp = await http_client.request(method, url, headers=headers, **kwargs)

            if _is_rate_limited(resp):
                retry_after = _parse_retry_after(resp)
                if attempt < _MAX_RETRIES - 1:
                    _logger.warning(
                        "Rate-limited by GitHub (attempt %d/%d), waiting %.1fs",
                        attempt + 1,
                        _MAX_RETRIES,
                        retry_after,
                    )
                    await asyncio.sleep(retry_after)
                    continue
            return resp
        return resp  # last attempt result

    async def list_org_repositories(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        org_q = quote(self.org, safe="")
        next_url: str | None = f"{_GITHUB_API}/orgs/{org_q}/repos"
        params: dict[str, Any] | None = {"per_page": 100}

        while next_url is not None:
            resp = await self._request("GET", next_url, params=params)
            if resp.status_code != 200:
                raise GitHubApiError(resp.status_code, resp.text)
            batch: list[dict[str, Any]] = resp.json()
            for repo in batch:
                if not repo.get("archived") and not repo.get("disabled"):
                    results.append(repo)
            next_link = resp.links.get("next")
            next_url = next_link.get("url") if next_link else None
            params = None

        return results

    async def list_repo_workflows(self, owner: str, repo: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        owner_q = quote(owner, safe="")
        repo_q = quote(repo, safe="")
        next_url: str | None = (
            f"{_GITHUB_API}/repos/{owner_q}/{repo_q}/actions/workflows"
        )
        params: dict[str, Any] | None = {"per_page": 100}

        while next_url is not None:
            resp = await self._request("GET", next_url, params=params)
            if resp.status_code == 404:
                return []
            if resp.status_code != 200:
                raise GitHubApiError(resp.status_code, resp.text)
            data: dict[str, Any] = resp.json()
            workflows: list[dict[str, Any]] = data.get("workflows", [])
            results.extend(workflows)
            next_link = resp.links.get("next")
            next_url = next_link.get("url") if next_link else None
            params = None

        return results

    async def get_workflow_file(
        self, owner: str, repo: str, path: str
    ) -> tuple[str | None, str | None]:
        owner_q = quote(owner, safe="")
        repo_q = quote(repo, safe="")
        path_q = quote(path.lstrip("/"), safe="/")
        resp = await self._request(
            "GET",
            f"{_GITHUB_API}/repos/{owner_q}/{repo_q}/contents/{path_q}",
        )
        if resp.status_code == 404:
            return None, None
        if resp.status_code != 200:
            raise GitHubApiError(resp.status_code, resp.text)
        data = resp.json()
        encoded = data.get("content", "")
        sha = data.get("sha")
        try:
            content = base64.b64decode(encoded).decode("utf-8")
        except Exception:
            content = None
        return content, sha

    async def dispatch_workflow(
        self,
        owner: str,
        repo: str,
        workflow_id: int | str,
        ref: str,
        inputs: dict[str, Any] | None = None,
    ) -> WorkflowDispatchResult:
        if not ref or not ref.strip():
            raise ValueError("ref is empty")

        owner_q = quote(owner, safe="")
        repo_q = quote(repo, safe="")
        workflow_q = quote(str(workflow_id), safe="")
        resp = await self._request(
            "POST",
            f"{_GITHUB_API}/repos/{owner_q}/{repo_q}/actions/workflows/{workflow_q}/dispatches",
            json={
                "ref": ref,
                "inputs": _stringify_inputs(inputs),
                "return_run_details": True,
            },
        )
        run_url: str | None = None
        if resp.status_code == 200:
            try:
                data = resp.json()
            except Exception:
                data = None
            if isinstance(data, dict):
                html_url = data.get("html_url")
                if isinstance(html_url, str):
                    run_url = html_url
        return WorkflowDispatchResult(
            status_code=resp.status_code,
            body=resp.text,
            run_url=run_url,
        )
