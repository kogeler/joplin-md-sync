"""Full HTTP OAuth exchanges against a mocked upstream; no static verifier."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.server.auth import jwt_issuer
from fastmcp.server.auth.oauth_proxy import proxy
from key_value.aio._utils import managed_entry, time_to_live
from key_value.aio.stores.filetree import store as filetree_store
from key_value.aio.stores.memory import MemoryStore
from mcp.server.auth.handlers import token as token_handler
from mcp.server.auth.provider import RegistrationError
from mcp.shared.auth import OAuthClientInformationFull
from starlette.testclient import TestClient

from joplin_md_sync import github_oauth, oauth_audit, rate_limit
from joplin_md_sync.github_oauth import (
    CHATGPT_CALLBACK,
    CLAUDE_CALLBACK,
    HOSTED_CALLBACKS,
    OwnerGitHubOAuth,
)
from joplin_md_sync.oauth_boundary import OAuthBoundary
from joplin_md_sync.oauth_store import OAuthState
from tests.oauth.fake_github import MockGitHub
from tests.oauth.helpers import OAuthArguments

BASE = "https://joplin.example.invalid"


def application(github: MockGitHub, storage: MemoryStore | None = None):
    auth = OwnerGitHubOAuth(
        client_id="fixture-client",
        client_secret="fixture-secret",
        user_id="42",
        base_url=BASE,
        signing_key=b"fixture-key-with-at-least-32-bytes",
        storage=storage if storage is not None else MemoryStore(),
        client_factory=github.client,
    )
    mcp = FastMCP("OAuth fixture", auth=auth)

    @mcp.tool
    def echo(text: str) -> str:
        return text

    app = mcp.http_app(
        path="/oauth/mcp",
        stateless_http=True,
        json_response=True,
    )
    app.add_middleware(OAuthBoundary)
    return app


def begin_authorization(
    client: TestClient, *, name="Fixture", metadata=None, callback=CLAUDE_CALLBACK
):
    register = client.post(
        "/register",
        json={
            "client_name": name,
            "redirect_uris": [callback],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            **(metadata or {}),
        },
    )
    assert register.status_code == 201, register.text
    client_id = register.json()["client_id"]
    verifier = "fixture-pkce-verifier-" + "x" * 43
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    response = client.get(
        "/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": callback,
            "response_type": "code",
            "scope": "read:user",
            "state": "fixture-client-state",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": str(client.base_url).rstrip("/") + "/oauth/mcp",
        },
    )
    assert response.status_code == 302, response.text
    page = client.get(response.headers["location"])
    assert page.status_code == 200
    fields = dict(re.findall(r'name="([^\"]+)"[^>]*value="([^\"]*)"', page.text))
    assert fields.get("csrf_token")
    return client_id, verifier, fields, page


def authorize(
    client: TestClient, github: MockGitHub, *, callback=CLAUDE_CALLBACK, metadata=None
) -> tuple[str, str, httpx2.Response]:
    client_id, verifier, fields, _ = begin_authorization(
        client, callback=callback, metadata=metadata
    )
    fields["action"] = "approve"
    consent = client.post("/consent", data=fields)
    assert consent.status_code == 302, consent.text
    returned = github.authorize(consent.headers["location"])
    result = client.get(returned)
    return client_id, verifier, result


def exchange(
    client: TestClient, client_id: str, verifier: str, callback: str, *, redirect_uri=None
):
    """Redeem the code in `callback`, the client's returned callback URL."""
    redirect_uri = redirect_uri or callback.split("?", 1)[0]
    query = parse_qs(urlsplit(callback).query)
    assert redirect_uri in HOSTED_CALLBACKS
    assert callback.startswith(redirect_uri + "?")
    assert query["state"] == ["fixture-client-state"]
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "client_id": client_id,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "resource": str(client.base_url).rstrip("/") + "/oauth/mcp",
        },
    )


def test_owner_flow_refresh_and_replay() -> None:
    github = MockGitHub()
    with TestClient(application(github), base_url=BASE, follow_redirects=False) as client:
        denied = client.post("/oauth/mcp", json={})
        assert denied.status_code == 401
        assert "oauth-protected-resource" in denied.headers["www-authenticate"]
        client_id, verifier, returned = authorize(client, github)
        assert returned.status_code == 302, returned.text
        callback = returned.headers["location"]
        response = exchange(client, client_id, verifier, callback)
        assert response.status_code == 200, response.text
        tokens = response.json()
        assert tokens["expires_in"] == 3600
        assert tokens["access_token"] not in github.access
        repeated = exchange(client, client_id, verifier, callback)
        assert repeated.status_code == 401, repeated.text
        assert repeated.json()["error"] == "invalid_grant"
        headers = {
            "Authorization": "Bearer " + tokens["access_token"],
            "Accept": "application/json, text/event-stream",
        }
        listing = client.post(
            "/oauth/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers
        )
        assert listing.status_code == 200, listing.text
        assert listing.json()["result"]["tools"][0]["name"] == "echo"
        payload = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        }
        refreshed = client.post("/token", data=payload)
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["refresh_token"] != tokens["refresh_token"]
        assert github.refresh_count == 1
        replay = client.post("/token", data=payload)
        assert replay.status_code == 401
        assert replay.json()["error"] == "invalid_grant"


@pytest.mark.parametrize("foreign,missing_refresh", [(True, False), (False, True)])
def test_callback_rejects_foreign_account_and_missing_refresh(
    foreign: bool, missing_refresh: bool
) -> None:
    github = MockGitHub()
    github.user_id = 43 if foreign else 42
    github.include_refresh = not missing_refresh
    with TestClient(application(github), base_url=BASE, follow_redirects=False) as client:
        _, _, returned = authorize(client, github)
        assert returned.status_code == (403 if foreign else 400)
        assert "location" not in returned.headers
        assert (
            "GitHub account is not permitted" in returned.text
            if foreign
            else "expiring token profile required" in returned.text
        )
        assert client.post("/oauth/mcp", json={}).status_code == 401


def test_concurrent_code_and_refresh_are_single_use() -> None:
    github = MockGitHub()
    with TestClient(application(github), base_url=BASE, follow_redirects=False) as client:
        client_id, verifier, returned = authorize(client, github)
        assert returned.status_code == 302
        callback = returned.headers["location"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(lambda _: exchange(client, client_id, verifier, callback), range(2))
            )
        assert sorted(response.status_code for response in responses) == [200, 401]
        tokens = next(response.json() for response in responses if response.status_code == 200)
        payload = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: client.post("/token", data=payload), range(2)))
        assert sorted(response.status_code for response in responses) == [200, 401]
        assert github.refresh_count == 1


def test_signed_wrong_audience_issuer_type_and_expired_tokens_are_rejected():
    github = MockGitHub()
    with TestClient(application(github), base_url=BASE, follow_redirects=False) as client:
        client_id, verifier, returned = authorize(client, github)
        tokens = exchange(client, client_id, verifier, returned.headers["location"]).json()
        header, encoded, _ = tokens["access_token"].split(".")
        claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        for changes in (
            {"aud": BASE + "/mcp"},
            {"iss": "https://attacker.invalid"},
            {"exp": 1},
            {"token_use": "refresh"},
        ):
            payload = (
                base64.urlsafe_b64encode(json.dumps({**claims, **changes}).encode())
                .rstrip(b"=")
                .decode()
            )
            message = header + "." + payload
            signature = (
                base64.urlsafe_b64encode(
                    hmac.digest(b"fixture-key-with-at-least-32-bytes", message.encode(), "sha256")
                )
                .rstrip(b"=")
                .decode()
            )
            bad = message + "." + signature
            assert (
                client.post(
                    "/oauth/mcp", json={}, headers={"Authorization": "Bearer " + bad}
                ).status_code
                == 401
            )
        assert (
            client.post(
                "/oauth/mcp",
                json={},
                headers={"Authorization": "Bearer " + tokens["refresh_token"]},
            ).status_code
            == 401
        )
        # Existing signed subject/login claims never override GitHub's /user ID.
        github.access = dict.fromkeys(github.access, 43)
        assert (
            client.post(
                "/oauth/mcp",
                json={},
                headers={"Authorization": "Bearer " + tokens["access_token"]},
            ).status_code
            == 403
        )


def registry_states(storage: MemoryStore) -> dict[str, str]:
    saved = asyncio.run(storage.get("clients", collection=github_oauth.REGISTRY_COLLECTION))
    return {key: entry["state"] for key, entry in (saved or {"clients": {}})["clients"].items()}


def registration(client_id: str) -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id=client_id, redirect_uris=[CLAUDE_CALLBACK], token_endpoint_auth_method="none"
    )


def test_pending_registrations_expire_without_reset(monkeypatch) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(github_oauth, "time", SimpleNamespace(time=lambda: clock[0]))
    storage = MemoryStore()
    auth = OwnerGitHubOAuth(
        client_id="fixture-client",
        client_secret="fixture-secret",
        user_id="42",
        base_url=BASE,
        signing_key=b"fixture-key-with-at-least-32-bytes",
        storage=storage,
    )

    async def scenario() -> None:
        for index in range(github_oauth.MAX_PENDING_CLIENTS):
            await auth.register_client(registration("pending-" + str(index)))
        with pytest.raises(RegistrationError):
            await auth.register_client(registration("excess"))
        assert await auth.get_client("pending-0") is not None
        clock[0] += github_oauth.PENDING_CLIENT_TTL + 1
        assert await auth.get_client("pending-0") is None
        # Expired pending entries release capacity and their stored records.
        await auth.register_client(registration("after-expiry"))
        assert await auth._client_store.get(key="pending-0") is None

    asyncio.run(scenario())
    assert registry_states(storage) == {"after-expiry": "pending"}


def test_owner_login_establishes_client_and_foreign_or_abandoned_stay_pending() -> None:
    github = MockGitHub()
    storage = MemoryStore()
    with TestClient(application(github, storage), base_url=BASE, follow_redirects=False) as client:
        abandoned, _, _, _ = begin_authorization(client)
        owner, verifier, callback = authorize(client, github)
        assert exchange(client, owner, verifier, callback.headers["location"]).status_code == 200
        github.user_id = 43
        foreign, _, returned = authorize(client, github)
        assert returned.status_code == 403
    assert registry_states(storage) == {
        abandoned: "pending",
        owner: "established",
        foreign: "pending",
    }


def test_established_cap_refuses_new_owner_clients_without_eviction(monkeypatch) -> None:
    monkeypatch.setattr(github_oauth, "MAX_ESTABLISHED_CLIENTS", 1)
    github = MockGitHub()
    storage = MemoryStore()
    with TestClient(application(github, storage), base_url=BASE, follow_redirects=False) as client:
        first, verifier, callback = authorize(client, github)
        tokens = exchange(client, first, verifier, callback.headers["location"]).json()
        second, verifier, callback = authorize(client, github)
        refused = exchange(client, second, verifier, callback.headers["location"])
        assert refused.status_code == 400
        assert refused.json()["error"] == "invalid_client"
        renewed = client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "client_id": first,
                "refresh_token": tokens["refresh_token"],
            },
        )
        assert renewed.status_code == 200
    assert registry_states(storage) == {first: "established", second: "pending"}


def test_unreleased_registration_list_is_read_as_pending() -> None:
    storage = MemoryStore()
    asyncio.run(
        storage.put(
            "clients", {"ids": ["legacy-client"]}, collection=github_oauth.REGISTRY_COLLECTION
        )
    )
    auth = OwnerGitHubOAuth(
        client_id="fixture-client",
        client_secret="fixture-secret",
        user_id="42",
        base_url=BASE,
        signing_key=b"fixture-key-with-at-least-32-bytes",
        storage=storage,
    )
    asyncio.run(auth.register_client(registration("new-client")))
    assert registry_states(storage) == {"legacy-client": "pending", "new-client": "pending"}


def test_consent_page_warns_once_and_keeps_its_security_headers() -> None:
    github = MockGitHub()
    with TestClient(application(github), base_url=BASE, follow_redirects=False) as client:
        _, _, _, page = begin_authorization(client)
        assert page.text.count("Only continue if you started this.") == 1
        assert page.headers["x-frame-options"] == "DENY"
        assert page.headers["content-length"] == str(len(page.content))
        assert any(name.startswith("__Host-MCP_CONSENT_STATE_") for name in page.cookies)
        # The warning does not change the approval itself.
        client_id, verifier, callback = authorize(client, github)
        assert callback.status_code == 302
        tokens = exchange(client, client_id, verifier, callback.headers["location"])
        assert tokens.status_code == 200


def test_consent_page_without_its_heading_fails_closed(monkeypatch, caplog) -> None:
    from fastmcp.server.auth.oauth_proxy import consent

    original = consent.create_consent_html
    monkeypatch.setattr(
        consent,
        "create_consent_html",
        lambda **fields: original(**fields).replace("Application Access Request", "Changed"),
    )
    github = MockGitHub()
    with (
        caplog.at_level("INFO", logger="joplin_md_sync.oauth.audit"),
        TestClient(application(github), base_url=BASE, follow_redirects=False) as client,
    ):
        register = client.post(
            "/register",
            json={"redirect_uris": [CLAUDE_CALLBACK], "token_endpoint_auth_method": "none"},
        )
        start = client.get(
            "/authorize",
            params={
                "client_id": register.json()["client_id"],
                "redirect_uri": CLAUDE_CALLBACK,
                "response_type": "code",
                "state": "fixture-client-state",
                "code_challenge": "x" * 43,
                "code_challenge_method": "S256",
            },
        )
        page = client.get(start.headers["location"])
    assert page.status_code == 500
    assert "Allow Access" not in page.text
    assert "oauth_audit event=consent_warning_missing" in caplog.text


def boundary_client(established: set[str]) -> TestClient:
    async def reached(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def classify(client_id: str) -> bool:
        return client_id in established

    return TestClient(OAuthBoundary(reached, client_classifier=classify))


def test_established_clients_have_separate_token_budgets(monkeypatch) -> None:
    # A fixed clock keeps the buckets from refilling on a slow runner.
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(monotonic=lambda: 0.0))
    client = boundary_client({"owner", "second"})

    def status(**form: str) -> int:
        return client.post("/token", data={"grant_type": "refresh_token", **form}).status_code

    # Unknown, missing and duplicate client IDs share the anonymous budget.
    anonymous = [status(client_id="unknown") for _ in range(30)]
    anonymous += [status() for _ in range(30)]
    duplicate = client.post(
        "/token",
        content="grant_type=refresh_token&client_id=owner&client_id=owner",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert anonymous == [200] * 60 and duplicate.status_code == 429
    assert status(client_id="owner") == 200
    owner = [status(client_id="owner") for _ in range(20)]
    assert owner[-1] == 429 and owner.count(200) == 19
    # Each established client has its own budget.
    assert status(client_id="second") == 200


# The registration metadata of ChatGPT's published client document.
CHATGPT_METADATA = {
    "client_name": "ChatGPT",
    "client_uri": "https://chatgpt.com/",
    "logo_uri": "https://persistent.oaistatic.com/sonic/misc/openai-logo.png",
}
TOOLS_LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"}


def refresh_grant(client: TestClient, client_id: str, refresh_token: str) -> httpx2.Response:
    return client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
        },
    )


@pytest.mark.parametrize("auth_method", ["none", "client_secret_post"])
def test_chatgpt_signs_in_next_to_claude(monkeypatch, caplog, auth_method) -> None:
    monkeypatch.setattr(oauth_audit, "_throttle", oauth_audit._Throttle())
    github = MockGitHub()
    clients = {
        CLAUDE_CALLBACK: None,
        CHATGPT_CALLBACK: {**CHATGPT_METADATA, "token_endpoint_auth_method": auth_method},
    }
    grants = {}
    with (
        caplog.at_level("INFO", logger=oauth_audit.AUDIT_LOGGER),
        TestClient(application(github), base_url=BASE, follow_redirects=False) as client,
    ):
        for callback, metadata in clients.items():
            client_id, verifier, returned = authorize(
                client, github, callback=callback, metadata=metadata
            )
            assert returned.status_code == 302, returned.text
            assert returned.headers["location"].startswith(callback + "?")
            tokens = exchange(client, client_id, verifier, returned.headers["location"])
            assert tokens.status_code == 200, tokens.text
            grants[callback] = client_id, tokens.json()
        # Both grants stay usable side by side and refresh independently.
        for callback, (client_id, tokens) in grants.items():
            listing = client.post(
                "/oauth/mcp", json=TOOLS_LIST, headers=bearer(tokens["access_token"])
            )
            assert listing.status_code == 200, listing.text
            refreshed = refresh_grant(client, client_id, tokens["refresh_token"])
            assert refreshed.status_code == 200, refreshed.text
            grants[callback] = client_id, refreshed.json()
        # A refresh token works only for the client it was issued to, and a
        # refused attempt by the other client does not consume it.
        (claude, claude_tokens), (chatgpt, _) = grants.values()
        assert refresh_grant(client, chatgpt, claude_tokens["refresh_token"]).status_code != 200
        assert refresh_grant(client, claude, claude_tokens["refresh_token"]).status_code == 200
    assert f"client_registered client={claude[:8]} callback=claude" in caplog.text
    assert f"client_registered client={chatgpt[:8]} callback=chatgpt" in caplog.text


def test_authorization_responses_identify_the_issuer() -> None:
    github = MockGitHub()
    with TestClient(application(github), base_url=BASE, follow_redirects=False) as client:
        metadata = client.get("/.well-known/oauth-authorization-server").json()
        resource = client.get("/.well-known/oauth-protected-resource/oauth/mcp").json()
        issuer = metadata["issuer"]
        # ChatGPT returns to its stable callback only under these conditions.
        assert metadata["authorization_response_iss_parameter_supported"] is True
        assert resource["authorization_servers"] == [issuer]
        assert metadata["code_challenge_methods_supported"] == ["S256"]
        assert not metadata.get("client_id_metadata_document_supported")

        def returned_issuer(response: httpx2.Response) -> list[str]:
            assert response.status_code in {302, 303}, response.text
            target = urlsplit(response.headers["location"])
            assert f"{target.scheme}://{target.netloc}{target.path}" == CHATGPT_CALLBACK
            return parse_qs(target.query)["iss"]

        _, _, approved = authorize(client, github, callback=CHATGPT_CALLBACK)
        _, _, fields, _ = begin_authorization(client, callback=CHATGPT_CALLBACK)
        denied = client.post("/consent", data={**fields, "action": "deny"})
        client_id = client.post(
            "/register",
            json={"redirect_uris": [CHATGPT_CALLBACK], "token_endpoint_auth_method": "none"},
        ).json()["client_id"]
        request = {
            "client_id": client_id,
            "redirect_uri": CHATGPT_CALLBACK,
            "response_type": "code",
            "state": "fixture-client-state",
        }
        missing_pkce = client.get("/authorize", params=request)
        wrong_resource = client.get(
            "/authorize",
            params={
                **request,
                "code_challenge": "x" * 43,
                "code_challenge_method": "S256",
                "resource": BASE + "/other",
            },
        )
        for response in (approved, denied, missing_pkce, wrong_resource):
            assert returned_issuer(response) == [issuer]


def test_each_client_returns_only_to_its_own_hosted_callback(monkeypatch, caplog) -> None:
    monkeypatch.setattr(oauth_audit, "_throttle", oauth_audit._Throttle())
    github = MockGitHub()
    with (
        caplog.at_level("INFO", logger=oauth_audit.AUDIT_LOGGER),
        TestClient(application(github), base_url=BASE, follow_redirects=False) as client,
    ):
        valid = {
            "response_type": "code",
            "state": "fixture-client-state",
            "code_challenge": "x" * 43,
            "code_challenge_method": "S256",
        }
        for registered, requested in (
            (CLAUDE_CALLBACK, CHATGPT_CALLBACK),
            (CHATGPT_CALLBACK, CLAUDE_CALLBACK),
        ):
            client_id = client.post(
                "/register",
                json={"redirect_uris": [registered], "token_endpoint_auth_method": "none"},
            ).json()["client_id"]
            request = {**valid, "client_id": client_id, "redirect_uri": requested}
            response = client.get("/authorize", params=request)
            assert response.status_code == 400
            assert "location" not in response.headers
            assert response.json()["error_description"] == github_oauth.CALLBACK_REJECTED
            # Request errors are not redirected to the other assistant either.
            missing_pkce = {**request}
            del missing_pkce["code_challenge"]
            for params in (missing_pkce, {**request, "scope": "repo"}):
                response = client.get("/authorize", params=params)
                assert response.status_code == 400, response.headers.get("location")
                assert "location" not in response.headers
        # A client ID metadata document URL is not a registered client.
        response = client.get(
            "/authorize",
            params={
                **valid,
                "client_id": "https://chatgpt.com/oauth/client.json",
                "redirect_uri": CHATGPT_CALLBACK,
            },
        )
        assert response.status_code == 400
        assert "location" not in response.headers
        for redirect_uris in (
            [CLAUDE_CALLBACK, CHATGPT_CALLBACK],
            [CHATGPT_CALLBACK, "https://attacker.invalid/callback"],
            ["https://chatgpt.com/connector/oauth/fixture-connection"],
        ):
            response = client.post(
                "/register",
                json={"redirect_uris": redirect_uris, "token_endpoint_auth_method": "none"},
            )
            assert response.status_code == 400
            assert response.json()["error"] == "invalid_redirect_uri"
    assert not github.codes
    assert "registration_rejected reason=redirect_uri" in caplog.text
    assert "registration_rejected reason=chatgpt_connection_callback" in caplog.text


def test_equivalent_callback_spellings_return_to_the_exact_callback() -> None:
    github = MockGitHub()
    with TestClient(application(github), base_url=BASE, follow_redirects=False) as client:
        for spelling, callback in (
            ("https://CLAUDE.AI/api/mcp/auth_callback", CLAUDE_CALLBACK),
            ("https://claude.ai:443/api/mcp/auth_callback", CLAUDE_CALLBACK),
            ("https://ChatGPT.com:443/connector_platform_oauth_redirect", CHATGPT_CALLBACK),
        ):
            register = client.post(
                "/register",
                json={"redirect_uris": [spelling], "token_endpoint_auth_method": "none"},
            )
            assert register.status_code == 201, register.text
            assert register.json()["redirect_uris"] == [callback]
            response = client.get(
                "/authorize",
                params={
                    "client_id": register.json()["client_id"],
                    "redirect_uri": spelling,
                    "response_type": "code",
                    "state": "fixture-client-state",
                },
            )
            assert response.status_code == 302, response.text
            assert response.headers["location"].startswith(callback + "?")


def controlled_clock(monkeypatch, github: MockGitHub):
    """Advance one clock for the service, FastMCP, the SDK, GitHub and the store."""
    offset = [0.0]

    def now() -> float:
        return time.time() + offset[0]

    def utc_now() -> datetime:
        return datetime.fromtimestamp(now(), tz=UTC)

    def utc_now_plus(seconds: float) -> datetime:
        return utc_now() + timedelta(seconds=seconds)

    for module in (github_oauth, proxy, jwt_issuer, token_handler):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=now))
    for module in (time_to_live, managed_entry, filetree_store):
        monkeypatch.setattr(module, "now", utc_now)
    for module in (time_to_live, managed_entry):
        monkeypatch.setattr(module, "now_plus", utc_now_plus)

    def advance(seconds: float) -> None:
        offset[0] += seconds
        github.clock_offset = offset[0]

    return advance


def test_registration_lives_as_long_as_its_grant(monkeypatch, tmp_path) -> None:
    github = MockGitHub()
    advance = controlled_clock(monkeypatch, github)
    lifetime = github_oauth.REGISTRY_TTL
    with OAuthState(OAuthArguments(tmp_path).config()) as state:
        storage = state.store
        assert storage is not None
        with TestClient(
            application(github, storage), base_url=BASE, follow_redirects=False
        ) as client:
            client_id, verifier, returned = authorize(client, github, callback=CHATGPT_CALLBACK)
            tokens = exchange(client, client_id, verifier, returned.headers["location"]).json()

            def refresh() -> httpx2.Response:
                nonlocal tokens
                response = refresh_grant(client, client_id, tokens["refresh_token"])
                if response.status_code == 200:
                    tokens = response.json()
                return response

            # A refresh soon after sign-in, then one shortly before that refresh
            # grant ends: the registration lasts as long as the grant.
            advance(86400)
            assert refresh().status_code == 200
            for _ in range(2):
                advance(lifetime - 3600)
                response = refresh()
                assert response.status_code == 200, response.text
            listing = client.post(
                "/oauth/mcp", json=TOOLS_LIST, headers=bearer(tokens["access_token"])
            )
            assert listing.status_code == 200, listing.text
            renewed = github_oauth.time.time()
            # Unused for the whole state lifetime, grant and registration expire.
            advance(lifetime + 1)
            assert refresh().status_code != 200
            response = client.get(
                "/authorize",
                params={
                    "client_id": client_id,
                    "redirect_uri": CHATGPT_CALLBACK,
                    "response_type": "code",
                    "code_challenge": "x" * 43,
                    "code_challenge_method": "S256",
                },
            )
            assert response.status_code == 400
            assert "location" not in response.headers
        advance(-(lifetime + 1))
        # Installed state keeps this record format across upgrades.
        saved = asyncio.run(storage.get("clients", collection=github_oauth.REGISTRY_COLLECTION))
        assert saved is not None
        (entry,) = saved["clients"].values()
        assert set(saved) == {"clients"} and list(saved["clients"]) == [client_id]
        assert entry["state"] == "established"
        assert type(entry["since"]) is int and abs(entry["since"] - renewed) < 600


class FailingClientWrites(MemoryStore):
    """Memory storage whose downstream client record writes can be made to fail."""

    def __init__(self) -> None:
        super().__init__()
        self.fail = False

    async def put(self, key, value, *, collection=None, ttl=None):
        if self.fail and collection == "mcp-oauth-proxy-clients":
            raise OSError("fixture storage failure")
        await super().put(key, value, collection=collection, ttl=ttl)


def test_failed_renewal_keeps_the_rotated_grant(caplog) -> None:
    github = MockGitHub()
    storage = FailingClientWrites()
    with (
        caplog.at_level("WARNING", logger="joplin_md_sync.oauth"),
        TestClient(application(github, storage), base_url=BASE, follow_redirects=False) as client,
    ):
        client_id, verifier, returned = authorize(client, github)
        tokens = exchange(client, client_id, verifier, returned.headers["location"]).json()
        storage.fail = True
        refreshed = refresh_grant(client, client_id, tokens["refresh_token"])
        assert refreshed.status_code == 200, refreshed.text
        assert "OAuth registration renewal failed (OSError)" in caplog.text
        storage.fail = False
        again = refresh_grant(client, client_id, refreshed.json()["refresh_token"])
        assert again.status_code == 200, again.text
        listing = client.post(
            "/oauth/mcp", json=TOOLS_LIST, headers=bearer(again.json()["access_token"])
        )
        assert listing.status_code == 200, listing.text


def test_startup_announcement_survives_unreadable_state(caplog) -> None:
    class Unreadable(MemoryStore):
        async def get(self, key, *, collection=None):
            raise ValueError("fixture decryption failure")

    auth = OwnerGitHubOAuth(
        client_id="fixture-client",
        client_secret="fixture-secret",
        user_id="42",
        base_url=BASE,
        signing_key=b"fixture-key-with-at-least-32-bytes",
        storage=Unreadable(),
    )
    with caplog.at_level("INFO", logger="joplin_md_sync.oauth.audit"):
        asyncio.run(auth.announce_started())
    assert "oauth_audit event=service_started" in caplog.text
