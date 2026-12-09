from __future__ import annotations

import asyncio
import base64
import datetime
import email.utils
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.dispatcher.limiter import TokenBucketRateLimiter
from app.core.errors import GitHubApiError
from app.plugins.github.client import GitHubClient, _parse_retry_after


@pytest.fixture(scope="module")
def rsa_private_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return pem.decode("utf-8")


def _make_client(
    pem: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> GitHubClient:
    http_client = httpx.AsyncClient(transport=transport) if transport else None
    return GitHubClient(
        app_id="12345",
        private_key=pem,
        org="acme",
        installation_id=999,
        rate_limiter=TokenBucketRateLimiter(rate=1000.0, capacity=1000.0),
        client=http_client,
    )


def _token_response(token: str = "ghs_test_token") -> httpx.Response:
    expires = (
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    return httpx.Response(201, json={"token": token, "expires_at": expires})


def test_repr_does_not_expose_private_key(rsa_private_key_pem: str) -> None:
    gh = _make_client(rsa_private_key_pem)
    assert "PRIVATE KEY" not in repr(gh)


def test_make_jwt_stays_within_github_10_minute_limit(
    rsa_private_key_pem: str,
) -> None:
    import jwt as pyjwt

    gh = _make_client(rsa_private_key_pem)
    token = gh._make_jwt()
    claims = pyjwt.decode(token, options={"verify_signature": False})
    assert claims["iss"] == "12345"
    assert claims["exp"] - claims["iat"] <= 600
    assert claims["exp"] - claims["iat"] == 360


async def test_shared_client_reused_and_closed_on_aclose(
    rsa_private_key_pem: str,
) -> None:
    gh = _make_client(rsa_private_key_pem)
    c1 = gh._get_client()
    c2 = gh._get_client()
    assert c1 is c2
    assert c1.timeout.read == 30.0
    assert not c1.is_closed

    await gh.aclose()
    assert c1.is_closed


async def test_concurrent_token_refresh_mints_once(rsa_private_key_pem: str) -> None:
    token_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        if request.url.path.endswith("/access_tokens"):
            token_calls += 1
            await asyncio.sleep(0.05)
            return _token_response(f"ghs_token_{token_calls}")
        return httpx.Response(200, json={"workflows": []})

    gh = _make_client(rsa_private_key_pem, transport=httpx.MockTransport(handler))
    assert gh.client is not None
    try:
        tokens = await asyncio.gather(
            gh._get_access_token(),
            gh._get_access_token(),
            gh._get_access_token(),
        )
    finally:
        await gh.client.aclose()

    assert token_calls == 1
    assert list(tokens) == ["ghs_token_1", "ghs_token_1", "ghs_token_1"]


async def test_list_repo_workflows_follows_link_pagination(
    rsa_private_key_pem: str,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return _token_response()
        calls.append(str(request.url))
        if "page=2" not in str(request.url):
            return httpx.Response(
                200,
                json={"workflows": [{"id": 1, "name": "CI"}]},
                headers={
                    "Link": (
                        "<https://api.github.com/repos/acme/app/actions/workflows"
                        '?per_page=100&page=2>; rel="next"'
                    )
                },
            )
        return httpx.Response(200, json={"workflows": [{"id": 2, "name": "Deploy"}]})

    gh = _make_client(rsa_private_key_pem, transport=httpx.MockTransport(handler))
    assert gh.client is not None
    try:
        workflows = await gh.list_repo_workflows("acme", "app")
    finally:
        await gh.client.aclose()

    assert [w["id"] for w in workflows] == [1, 2]
    assert len(calls) == 2


async def test_403_permission_error_is_not_retried(rsa_private_key_pem: str) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path.endswith("/access_tokens"):
            return _token_response()
        attempts += 1
        return httpx.Response(403, text="Resource not accessible by integration")

    gh = _make_client(rsa_private_key_pem, transport=httpx.MockTransport(handler))
    assert gh.client is not None
    try:
        with (
            patch(
                "app.plugins.github.client.asyncio.sleep", new_callable=AsyncMock
            ) as slp,
            pytest.raises(GitHubApiError) as exc_info,
        ):
            await gh.list_org_repositories()
    finally:
        await gh.client.aclose()

    assert exc_info.value.status_code == 403
    assert attempts == 1
    slp.assert_not_awaited()


async def test_403_with_rate_limit_headers_and_http_date_retry_after_retries(
    rsa_private_key_pem: str,
) -> None:
    attempts = 0
    future_http_date = email.utils.format_datetime(
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=5),
        usegmt=True,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path.endswith("/access_tokens"):
            return _token_response()
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                403,
                text="secondary rate limit",
                headers={"Retry-After": future_http_date},
            )
        return httpx.Response(200, json=[])

    gh = _make_client(rsa_private_key_pem, transport=httpx.MockTransport(handler))
    assert gh.client is not None
    with patch(
        "app.plugins.github.client.asyncio.sleep", new_callable=AsyncMock
    ) as slp:
        try:
            repos = await gh.list_org_repositories()
        finally:
            await gh.client.aclose()

    assert repos == []
    assert attempts == 2
    slp.assert_awaited_once()
    slept = slp.call_args[0][0]
    assert 0.0 <= slept <= 10.0


def test_parse_retry_after_handles_malformed_header() -> None:
    resp = httpx.Response(429, headers={"Retry-After": "not-a-number-or-date"})
    assert _parse_retry_after(resp, default=12.0) == 12.0


async def test_get_workflow_file_url_encodes_path_segments(
    rsa_private_key_pem: str,
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return _token_response()
        requested_paths.append(request.url.raw_path.decode("ascii"))
        encoded = base64.b64encode(b"on: workflow_dispatch\n").decode("ascii")
        return httpx.Response(200, json={"content": encoded, "sha": "sha1"})

    gh = _make_client(rsa_private_key_pem, transport=httpx.MockTransport(handler))
    assert gh.client is not None
    try:
        content, sha = await gh.get_workflow_file(
            "acme", "my repo", ".github/workflows/build #1?.yml"
        )
    finally:
        await gh.client.aclose()

    assert content == "on: workflow_dispatch\n"
    assert sha == "sha1"
    assert requested_paths == [
        "/repos/acme/my%20repo/contents/.github/workflows/build%20%231%3F.yml"
    ]


async def test_dispatch_workflow_stringifies_inputs_and_reads_run_url(
    rsa_private_key_pem: str,
) -> None:
    captured_body: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return _token_response()
        import json

        captured_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"html_url": "https://github.com/acme/app/actions/runs/42"},
        )

    gh = _make_client(rsa_private_key_pem, transport=httpx.MockTransport(handler))
    assert gh.client is not None
    try:
        result = await gh.dispatch_workflow(
            "acme",
            "app",
            501,
            "main",
            inputs={"flag": True, "count": 3, "empty": None},
        )
    finally:
        await gh.client.aclose()

    assert captured_body == {
        "ref": "main",
        "inputs": {"flag": "true", "count": "3"},
        "return_run_details": True,
    }
    assert result.status_code == 200
    assert result.run_url == "https://github.com/acme/app/actions/runs/42"
