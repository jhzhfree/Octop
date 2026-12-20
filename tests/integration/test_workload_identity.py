"""Workload registration, token issuance and revocation through Octop."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from octop.infra.db.repos.sso import WecomDirectoryMember
from octop.infra.identity.workloads import ASSERTION_TYPE
from octop.infra.server import OctopServer
from tests.support.app import octop_client
from tests.support.auth import auth_header, bootstrap_admin

ISSUER = "https://octop.example/identity"
RESOURCE = "https://mcp.example/mcp/acme/procurement/legacy"
APPROVAL = "/api/identity/v1/agent-enrollment-tickets"
ENROLL = "/identity/v1/agent-enrollments"
TOKEN = "/identity/v1/token"
STATUS_SECRET = "s" * 43


@pytest.fixture
async def identity_client(
    tmp_octop_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, dict[str, str], str, OctopServer]]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = tmp_octop_home / "issuer.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv("OCTOP_WORKLOAD_ISSUER", ISSUER)
    monkeypatch.setenv("OCTOP_WORKLOAD_DB", str(tmp_octop_home / "identity.sqlite"))
    monkeypatch.setenv("OCTOP_WORKLOAD_SIGNING_KEY_FILE", str(pem))
    status_key = tmp_octop_home / "status-key"
    status_key.write_text(STATUS_SECRET)
    monkeypatch.setenv("OCTOP_WORKLOAD_STATUS_SECRET_FILE", str(status_key))
    async with octop_client(tmp_octop_home) as (client, server):
        await bootstrap_admin(client, tmp_octop_home)
        auth = await auth_header(client)
        agents = (await client.get("/api/agents", headers=auth)).json()
        yield client, auth, agents[0]["agent_id"], server


def assertion(
    key: rsa.RSAPrivateKey,
    client_id: str,
    audience: str,
    **extra: str | int,
) -> str:
    now = int(time.time())
    payload = {
        "iss": client_id,
        "sub": client_id,
        "aud": audience,
        "iat": now,
        "exp": now + 30,
        "jti": str(uuid.uuid4()),
        **extra,
    }
    return jwt.encode(payload, key, algorithm="RS256")


async def test_enroll_exchange_replay_and_revoke(identity_client) -> None:
    client, auth, agent_id, server = identity_client
    approval = {"agent_id": agent_id, "audience": RESOURCE}
    assert (await client.post(APPROVAL, json=approval)).status_code == 401
    assert (await client.get("/api/identity/v1/config")).status_code == 401
    assert (await client.get("/api/identity/v1/config", headers=auth)).json() == {
        "enabled": True,
        "issuer": ISSUER,
    }
    assert (await client.get("/api/identity/v1/workloads", headers=auth)).json() == []

    response = await client.post(APPROVAL, json=approval, headers=auth)
    assert response.status_code == 201, response.text
    ticket = response.json()
    client_id = ticket["client_id"]
    status = f"/api/identity/v1/workloads/{client_id}"
    revocation = f"/identity/v1/workloads/{client_id}/revocation-state"
    gateway = {"Authorization": "Bearer " + STATUS_SECRET}
    assert (await client.get(revocation, headers=gateway)).status_code == 503
    page = (await client.get("/api/identity/v1/workloads?limit=1", headers=auth)).json()
    assert page[0]["client_id"] == client_id and page[0]["status"] == "pending"
    assert "ticket" not in page[0] and "ticket_hash" not in page[0]

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    form = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_assertion_type": ASSERTION_TYPE,
        "client_assertion": assertion(key, client_id, ticket["token_endpoint"]),
    }
    assert (await client.post(TOKEN, data=form)).status_code == 401
    enrollment = {"client_id": client_id, "ticket": ticket["ticket"], "public_key": public_key}
    digest = hashlib.sha256(ticket["ticket"].encode()).hexdigest()
    assert (
        await client.post(
            ENROLL,
            json={
                **enrollment,
                "assertion": assertion(
                    key, client_id, ticket["enrollment_endpoint"], ticket_hash="wrong"
                ),
            },
        )
    ).status_code == 401

    enrollment["assertion"] = assertion(
        key,
        client_id,
        ticket["enrollment_endpoint"],
        ticket_hash=digest,
    )
    assert (await client.post(ENROLL, json=enrollment)).status_code == 201
    assert (await client.post(ENROLL, json=enrollment)).status_code == 401

    for expected in ({"agent_id": "another-expert"}, {"resource": RESOURCE + "/other"}):
        wrong_binding = {
            **form,
            "client_assertion": assertion(key, client_id, ticket["token_endpoint"], **expected),
        }
        assert (await client.post(TOKEN, data=wrong_binding)).status_code == 401
    bound = {
        **form,
        "client_assertion": assertion(
            key, client_id, ticket["token_endpoint"], agent_id=agent_id, resource=RESOURCE
        ),
    }
    assert (await client.post(TOKEN, data=bound)).status_code == 200

    employee_id = server.services.repos.agent_repo.get(agent_id).user_id
    employee_assertion = assertion(
        key,
        client_id,
        ticket["token_endpoint"],
        employee_id=employee_id,
        agent_id=agent_id,
        resource=RESOURCE,
    )
    employee_token = (
        (await client.post(TOKEN, data={**form, "client_assertion": employee_assertion}))
        .raise_for_status()
        .json()["access_token"]
    )

    token_response = await client.post(TOKEN, data=form)
    assert token_response.status_code == 200, token_response.text
    issued = token_response.json()["access_token"]
    assert token_response.headers["cache-control"] == "no-store"
    jwks = (await client.get("/identity/.well-known/jwks.json")).json()
    jwk = jwt.PyJWK(jwks["keys"][0])
    claims = jwt.decode(issued, jwk.key, algorithms=["RS256"], audience=RESOURCE, issuer=ISSUER)
    assert jwt.get_unverified_header(issued)["typ"] == "at+jwt"
    assert claims["sub"] == claims["client_id"] == client_id
    assert claims["scope"] == "mcp:access" and claims["agent_id"] == agent_id
    employee_claims = jwt.decode(
        employee_token, jwk.key, algorithms=["RS256"], audience=RESOURCE, issuer=ISSUER
    )
    assert employee_claims["employee_id"] == employee_id and "employee_id" not in claims
    assert claims["exp"] - claims["iat"] == 300
    assert (await client.post(TOKEN, data=form)).status_code == 401
    assert (
        await client.post(
            TOKEN,
            data={
                **form,
                "client_assertion": assertion(key, client_id, RESOURCE),
            },
        )
    ).status_code == 401
    assert (
        await client.get("/api/agents", headers={"Authorization": "Bearer " + issued})
    ).status_code == 401

    assert (await client.delete(status, headers=auth)).status_code == 204
    assert (await client.get(revocation, headers=gateway)).json() == {"active": False}
    revoked = (await client.get(status, headers=auth)).json()
    assert revoked["status"] == "revoked"
    assert "public_key" not in revoked and "ticket_hash" not in revoked
    assert (
        await client.post(
            TOKEN,
            data={
                **form,
                "client_assertion": assertion(key, client_id, ticket["token_endpoint"]),
            },
        )
    ).status_code == 401


async def test_directory_generation_rotates_after_reactivation_even_within_one_second(
    identity_client,
):
    client, admin, _, server = identity_client
    owner = await server.user_manager.create(
        username="employee", password="TestPass12", role="user"
    )
    services = server.services
    services.repos.agent_repo.create(agent_id="employee-procurement", user_id=owner.id, name="采购")
    saved = await client.put(
        "/api/auth/oauth/providers/wecom",
        headers=admin,
        json={
            "client_id": "fixture-corp",
            "extra": {"agent_id": "100", "directory_required": True},
        },
    )
    assert saved.status_code == 200, saved.text
    repo = services.sso_repo
    provider = repo.get_by_kind("wecom")
    services.user_repo.upsert_sso_identity(owner.id, provider_id=provider.id, subject="worker")
    start = time.time_ns()
    enabled_member = {"worker": WecomDirectoryMember(True, "员工", ())}
    repo.publish_wecom_directory(provider, start, enabled_member, [])

    approved = await client.post(
        APPROVAL, json={"agent_id": "employee-procurement", "audience": RESOURCE}, headers=admin
    )
    assert approved.status_code == 201, approved.text
    ticket = approved.json()
    client_id = ticket["client_id"]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    enrolled = await client.post(
        ENROLL,
        json={
            "client_id": client_id,
            "ticket": ticket["ticket"],
            "public_key": public,
            "assertion": assertion(
                key,
                client_id,
                ticket["enrollment_endpoint"],
                ticket_hash=hashlib.sha256(ticket["ticket"].encode()).hexdigest(),
            ),
        },
    )
    assert enrolled.status_code == 201
    path = f"/identity/v1/workloads/{client_id}/policy"
    revocation = f"/identity/v1/workloads/{client_id}/revocation-state"
    gateway = {"Authorization": "Bearer " + STATUS_SECRET}
    assert (await client.get(path, headers=admin)).status_code == 401
    assert (await client.get(revocation, headers=admin)).status_code == 401
    active = await client.get(path, headers=gateway)
    assert active.headers["cache-control"] == "no-store"
    baseline = active.json()
    assert baseline["active"] is True and len(baseline["generation"]) == 64
    assert (await client.get(revocation, headers=gateway)).json() == baseline

    async def exchange(employee_id: int):
        return await client.post(
            TOKEN,
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_assertion_type": ASSERTION_TYPE,
                "client_assertion": assertion(
                    key, client_id, ticket["token_endpoint"], employee_id=employee_id
                ),
            },
        )

    assert (await exchange(owner.id + 1)).status_code == 401
    token = await exchange(owner.id)
    assert token.status_code == 200
    initial = jwt.decode(token.json()["access_token"], options={"verify_signature": False})
    assert initial["workload_generation"] == baseline["generation"]
    with services.db.transaction() as connection:
        connection.execute(
            "UPDATE wecom_directory_snapshots SET completed_at=0 WHERE provider_id=?",
            (provider.id,),
        )
    assert (await client.get(path, headers=gateway)).json() == {"active": False}
    assert (await client.get(revocation, headers=gateway)).status_code == 503
    assert (await exchange(owner.id)).status_code == 401

    repo.publish_wecom_directory(provider, start + 1, enabled_member, [])
    assert (await client.get(path, headers=gateway)).json() == baseline

    repo.publish_wecom_directory(provider, start + 2, {}, [])
    assert (await client.get(path, headers=gateway)).json() == {"active": False}
    assert (await client.get(revocation, headers=gateway)).json() == {"active": False}
    assert (await exchange(owner.id)).status_code == 401

    repo.publish_wecom_directory(provider, start + 3, enabled_member, [])
    restored = (await client.get(path, headers=gateway)).json()
    assert restored["active"] is True and restored["generation"] != baseline["generation"]
    replacement = await exchange(owner.id)
    assert replacement.status_code == 200
    claims = jwt.decode(replacement.json()["access_token"], options={"verify_signature": False})
    assert claims["workload_generation"] == restored["generation"]

    # A replica still running the previous schema writer cannot vouch for a workload generation.
    with services.db.transaction() as connection:
        connection.execute(
            "UPDATE wecom_directory_members SET active_generation=0 WHERE subject=?", ("worker",)
        )
    assert (await client.get(path, headers=gateway)).json() == {"active": False}
    assert (await client.get(revocation, headers=gateway)).status_code == 503
    repo.publish_wecom_directory(provider, start + 4, enabled_member, [])
    assert (await client.get(path, headers=gateway)).json()["generation"] != restored["generation"]


async def test_jira_admin_manages_private_bindings_without_reviving_server_keys(
    identity_client, monkeypatch, tmp_octop_home
):
    import json

    from octop.infra.enterprise_assistant.jira_config import jira_profile

    client, admin, agent_id, server = identity_client
    repos = server.services.repos
    employee = await server.user_manager.create(
        username="jira-member", password="TestPass12", role="user"
    )
    employee_auth = await auth_header(client, username=employee.username)
    repos.agent_repo.create(agent_id="other-private-expert", user_id=employee.id, name="Project")
    jira = "/api/admin/jira"
    endpoint = "https://mcp.example/mcp/acme/jira/modern"
    legacy = "octop-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    legacy_file = tmp_octop_home / "legacy-jira.json"
    legacy_file.write_text(
        json.dumps(
            {
                agent_id: {"client_id": legacy, "key_file": str(tmp_octop_home / "legacy.key")},
                "other-private-expert": {
                    "client_id": "octop-cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                    "key_file": str(tmp_octop_home / "other.key"),
                },
            }
        )
    )
    monkeypatch.setenv("OCTOP_JIRA_MCP_ENDPOINT", endpoint)
    monkeypatch.setenv("OCTOP_JIRA_ENROLLMENTS_FILE", str(legacy_file))

    assert (await client.get(jira, headers=employee_auth)).status_code == 403
    assert (
        await client.put(jira, headers=employee_auth, json={"endpoint": endpoint})
    ).status_code == 403
    assert (
        await client.post(f"{jira}/bindings/{agent_id}/test", headers=employee_auth)
    ).status_code == 403
    before = (await client.get(jira, headers=admin)).json()
    assert before["endpoint"] is None
    assert before["server_endpoint"] == endpoint
    assert all(row["source"] == "server" for row in before["bindings"])
    assert all(row["identity_status"] == "missing" for row in before["bindings"])
    assert "legacy.key" not in json.dumps(before)
    assert (
        await client.put(jira, headers=admin, json={"endpoint": "http://invalid/modern"})
    ).status_code == 422
    assert (await client.put(jira, headers=admin, json={"endpoint": endpoint})).status_code == 204

    route = f"{jira}/bindings/{agent_id}"
    entered = await client.put(route, headers=admin, json={})
    assert entered.status_code == 200, entered.text
    issued = entered.json()["client_id"]
    assert issued != legacy and entered.json()["source"] == "managed"
    assert jira_profile(repos, agent_id, include_key=True).private_key.startswith(b"-----BEGIN")
    assert jira_profile(repos, "other-private-expert").key_file.endswith("other.key")
    assert "BEGIN PRIVATE KEY" not in repos.settings_repo.get("enterprise_jira.v1")
    assert "encrypted_key" not in (await client.get(jira, headers=admin)).text

    async def current_binding(expert_id=agent_id):
        response = await client.get(jira, headers=admin)
        assert response.status_code == 200
        return next(row for row in response.json()["bindings"] if row["agent_id"] == expert_id)

    assert (await current_binding())["identity_status"] == "active"
    response = await client.put(
        "/api/auth/oauth/providers/wecom",
        headers=admin,
        json={
            "client_id": "fixture-corp",
            "extra": {"agent_id": "100", "directory_required": True},
        },
    )
    assert response.status_code == 200
    directory = repos.sso_repo
    provider = directory.get_by_kind("wecom")
    repos.user_repo.upsert_sso_identity(employee.id, provider_id=provider.id, subject="jira-owner")
    start = time.time_ns()
    members = {"jira-owner": WecomDirectoryMember(True, "Employee", ())}
    directory.publish_wecom_directory(provider, start, members, [])
    employee_expert = "other-private-expert"
    assert (
        await client.put(f"{jira}/bindings/{employee_expert}", headers=admin, json={})
    ).status_code == 200
    assert (await current_binding(employee_expert))["identity_status"] == "active"
    directory.publish_wecom_directory(provider, start + 1, {}, [])
    assert (await current_binding(employee_expert))["identity_status"] == "directory_blocked"
    directory.publish_wecom_directory(provider, start + 2, members, [])
    assert (await current_binding(employee_expert))["identity_status"] == "active"
    assert (
        await client.delete(f"/api/identity/v1/workloads/{issued}", headers=admin)
    ).status_code == 204
    assert (await current_binding())["identity_status"] == "revoked"

    updated_endpoint = "https://mcp.example/gateway/mcp/acme/jira-new/modern"
    assert (
        await client.put(jira, headers=admin, json={"endpoint": updated_endpoint})
    ).status_code == 204
    assert jira_profile(repos, agent_id) is None
    assert (await current_binding())["identity_status"] is None
    assert (await client.post(route + "/test", headers=admin)).json() == {"status": "unbound"}
    assert (await client.put(route, headers=admin, json={})).status_code == 409
    rebound = await client.put(route, headers=admin, json={"expected_client_id": issued})
    assert rebound.status_code == 200
    replacement = rebound.json()["client_id"]
    assert (await current_binding())["identity_status"] == "active"
    assert (await client.get(f"/api/identity/v1/workloads/{issued}", headers=admin)).json()[
        "status"
    ] == "revoked"
    assert (
        await client.delete(route, headers=admin, params={"client_id": issued})
    ).status_code == 409
    assert (
        await client.delete(route, headers=admin, params={"client_id": replacement})
    ).status_code == 204
    assert jira_profile(repos, agent_id) is None
    assert (await current_binding())["identity_status"] is None
    assert (await client.get(f"/api/identity/v1/workloads/{replacement}", headers=admin)).json()[
        "status"
    ] == "revoked"


async def test_jira_issue_admin_probe_checks_employee_scope_without_returning_issue(
    identity_client, monkeypatch
):
    from contextlib import asynccontextmanager

    from octop.infra.enterprise_assistant import jira
    from octop.infra.identity.workload_mcp import GatewayHttpError

    client, admin, agent_id, server = identity_client
    endpoint = "https://mcp.example/mcp/acme/jira/modern"
    base = "/api/admin/jira"
    route = f"{base}/bindings/{agent_id}"
    assert (await client.put(base, headers=admin, json={"endpoint": endpoint})).status_code == 204
    bound = await client.put(route, headers=admin, json={})
    assert bound.status_code == 200
    client_id = bound.json()["client_id"]
    bundle = server.services.repos
    owner_id = bundle.agent_repo.get(agent_id).user_id
    expected_agent_id = agent_id
    observed = []
    request_id = "b8edec5f-4241-4841-b34a-4ad9af9aef06"
    identity_status = None
    gateway_status = 200
    gateway_request_id = request_id

    @asynccontextmanager
    async def authorized(issuer, bound_id, key_file, ca, user, *, agent_id, resource, private_key):
        assert (issuer, bound_id, key_file, user, resource) == (
            ISSUER,
            client_id,
            "",
            owner_id,
            endpoint,
        )
        assert agent_id == expected_agent_id
        assert private_key.startswith(b"-----BEGIN")
        if identity_status:
            raise GatewayHttpError(identity_status)
        async with httpx.AsyncClient(transport=httpx.MockTransport(invoke)) as workload_client:
            yield workload_client, "fixture-token"

    replies = iter(
        [
            {
                "isError": False,
                "structuredContent": {
                    "asset_id": "PLAT",
                    "issue_key": "PLAT-42",
                    "summary": "Internal title",
                    "status": "Open",
                    "issue_type": "Task",
                },
            },
            {"isError": True, "structuredContent": {"code": "ASSET_UNAVAILABLE"}},
            {"isError": True, "structuredContent": {"code": "UPSTREAM_UNAVAILABLE"}},
        ]
    )

    async def invoke(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == endpoint
        assert request.headers["authorization"] == "Bearer fixture-token"
        body = json.loads(request.content)
        headers = {"X-Request-Id": gateway_request_id}
        if gateway_status != 200:
            return httpx.Response(gateway_status, text="private gateway detail", headers=headers)
        if body["method"] == "tools/list":
            grant_key = "io.enterprisemcp/invocationGranted"
            if body["params"].get("cursor") == "next-page":
                result = {
                    "tools": [
                        {
                            "name": "list_jira_issues",
                            "annotations": {"readOnlyHint": True},
                            "_meta": {grant_key: False},
                        }
                    ]
                }
            else:
                result = {
                    "tools": [
                        {
                            "name": "get_jira_issue",
                            "annotations": {"readOnlyHint": True},
                            "_meta": {grant_key: True, "private": "raw gateway metadata"},
                        }
                    ],
                    "nextCursor": "next-page",
                }
        else:
            assert body["method"] == "tools/call"
            assert body["params"]["name"] == "get_jira_issue"
            observed.append(body["params"]["arguments"])
            result = next(replies)
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": result}, headers=headers
        )

    monkeypatch.setattr(jira, "authorized_workload", authorized)
    payload = {"project_key": "PLAT", "issue_key": "PLAT-42", "expected_client_id": client_id}
    probe_url = route + "/test-issue"
    employee = await server.user_manager.create(
        username="jira-probe-member", password="TestPass12", role="user"
    )
    employee_auth = await auth_header(client, username=employee.username)
    assert (await client.post(probe_url, headers=employee_auth, json=payload)).status_code == 403
    assert (
        await client.post(probe_url, headers=admin, json={**payload, "issue_key": "FIN-42"})
    ).status_code == 422
    assert (
        await client.post(
            probe_url, headers=admin, json={**payload, "expected_client_id": "stale-client"}
        )
    ).status_code == 409
    assert not observed
    for status in ("verified", "issue_unavailable", "unavailable"):
        outcome = await client.post(probe_url, headers=admin, json=payload)
        assert outcome.status_code == 200
        expected = {"status": status, "gateway_request_id": request_id}
        if status == "unavailable":
            expected["diagnostic"] = "jira_upstream_unavailable"
        assert outcome.json() == expected
    assert observed == [{"asset_id": "PLAT", "issue_key": "PLAT-42"}] * 3
    activity = bundle.audit_repo.for_target(agent_id, ("jira.binding.test_issue",), limit=10)
    assert len(activity) == 3
    assert all(
        "PLAT-42" not in row.payload and "Internal title" not in row.payload for row in activity
    )
    assert json.loads(activity[0].payload)["gateway_request_id"] == request_id
    assert all(json.loads(row.payload)["client_id"] == client_id for row in activity)
    discovery = route + "/test"
    result = await client.post(discovery, headers=admin, params={"expected_client_id": "stale"})
    assert result.status_code == 409
    assert (await client.post(discovery, headers=admin)).json() == {
        "status": "ready",
        "gateway_request_id": request_id,
    }
    connection = await client.post(
        discovery, headers=admin, params={"expected_client_id": client_id, "include_tools": True}
    )
    assert connection.status_code == 200
    permissions = {"get_jira_issue": "available", "list_jira_issues": "discover_only"}
    assert connection.json() == {
        "status": "ready",
        "gateway_request_id": request_id,
        "tools": permissions,
    }
    history = await client.get(route + "/test-history", headers=admin)
    assert history.json()["items"][0]["tools"] == permissions
    assert history.json()["items"][1]["tools"] is None
    assert history.json()["current_client_id"] == client_id
    assert all(row["client_id"] == client_id for row in history.json()["items"])
    assert await jira.discover_jira_read_tools(bundle, agent_id, owner_id, client_id) == {
        "get_jira_issue"
    }
    identity_status = 401
    assert (await client.post(discovery, headers=admin)).json() == {
        "status": "unavailable",
        "diagnostic": "identity_rejected",
    }
    identity_status = 503
    assert (await client.post(discovery, headers=admin)).json() == {
        "status": "unavailable",
        "diagnostic": "identity_unavailable",
    }
    identity_status = None
    gateway_status = 403
    outcome = await client.post(discovery, headers=admin, params={"include_tools": True})
    assert outcome.json() == {
        "status": "unavailable",
        "diagnostic": "gateway_denied",
        "gateway_request_id": request_id,
    }
    discovery_event = bundle.audit_repo.for_target(agent_id, ("jira.binding.test",), limit=1)[0]
    assert json.loads(discovery_event.payload) == {**outcome.json(), "client_id": client_id}
    gateway_status = 503
    gateway_request_id = "untrusted header"
    outcome = await client.post(discovery, headers=admin)
    assert outcome.json() == {"status": "unavailable", "diagnostic": "gateway_unavailable"}
    assert (
        await client.delete(route, headers=admin, params={"client_id": client_id})
    ).status_code == 204
    assert (await client.post(probe_url, headers=admin, json=payload)).json() == {
        "status": "unbound"
    }
    assert (await client.post(discovery, headers=admin, params={"include_tools": True})).json() == {
        "status": "unbound"
    }
    history = (await client.get(route + "/test-history", headers=admin)).json()
    assert history["current_client_id"] is None
    assert [row["client_id"] for row in history["items"][:3]] == [None, None, client_id]


async def test_jira_project_admin_probe_verifies_list_without_disclosing_issues(
    identity_client, monkeypatch
):
    from contextlib import asynccontextmanager

    from octop.infra.enterprise_assistant import jira

    client, admin, agent_id, server = identity_client
    endpoint = "https://mcp.example/mcp/acme/jira/modern"
    base = "/api/admin/jira"
    route = f"{base}/bindings/{agent_id}"
    assert (await client.put(base, headers=admin, json={"endpoint": endpoint})).status_code == 204
    bound = await client.put(route, headers=admin, json={})
    assert bound.status_code == 200
    client_id = bound.json()["client_id"]
    bundle = server.services.repos
    owner = bundle.agent_repo.get(agent_id).user_id
    request_id = "bd6ab5ac-411c-45ee-a3c9-95fb5f224e89"
    observed = []
    project_payload = {
        "asset_id": "PLAT",
        "issues": [
            {
                "issue_key": "PLAT-42",
                "summary": "Internal title",
                "status": "Open",
                "issue_type": "Task",
            }
        ],
        "has_more": False,
    }
    replies = {
        "PLAT": {"isError": False, "structuredContent": project_payload},
        "VOID": {
            "isError": False,
            "structuredContent": {"asset_id": "VOID", "issues": [], "has_more": False},
        },
        "FIN": {"isError": True, "structuredContent": {"code": "ASSET_UNAVAILABLE"}},
        "OLD": {"isError": True, "structuredContent": {"code": "CAPABILITY_UNAVAILABLE"}},
        "OFF": {"isError": True, "structuredContent": {"code": "UPSTREAM_UNAVAILABLE"}},
        "BAD": {"isError": False, "structuredContent": {**project_payload, "asset_id": "BAD"}},
    }

    async def invoke(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == endpoint
        assert request.headers["authorization"] == "Bearer fixture-token"
        body = json.loads(request.content)
        assert body["method"] == "tools/call"
        assert body["params"]["name"] == "list_jira_issues"
        args = body["params"]["arguments"]
        project = args["asset_id"]
        assert args == {"asset_id": project}
        observed.append(project)
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body["id"], "result": replies[project]},
            headers={"X-Request-Id": request_id},
        )

    @asynccontextmanager
    async def authorized(
        issuer, bound_id, key_file, ca, user, *, agent_id: str, resource, private_key
    ):
        assert (issuer, bound_id, user, resource) == (ISSUER, client_id, owner, endpoint)
        assert agent_id == route.rsplit("/", 1)[-1]
        assert private_key.startswith(b"-----BEGIN")
        async with httpx.AsyncClient(transport=httpx.MockTransport(invoke)) as workload_client:
            yield workload_client, "fixture-token"

    monkeypatch.setattr(jira, "authorized_workload", authorized)
    employee = await server.user_manager.create(
        username="jira-project-member", password="TestPass12", role="user"
    )
    employee_auth = await auth_header(client, username=employee.username)
    path = route + "/test-project"
    payload = {"project_key": "PLAT", "expected_client_id": client_id}
    assert (await client.post(path, headers=employee_auth, json=payload)).status_code == 403
    assert (
        await client.post(path, headers=admin, json={**payload, "project_key": "PLAT OR FIN"})
    ).status_code == 422
    assert (
        await client.post(path, headers=admin, json={**payload, "expected_client_id": "stale"})
    ).status_code == 409
    assert not observed

    cases = (
        ("PLAT", "verified", None),
        ("VOID", "empty", None),
        ("FIN", "project_unavailable", None),
        ("OLD", "project_unavailable", None),
        ("OFF", "unavailable", "jira_upstream_unavailable"),
        ("BAD", "unavailable", "gateway_unavailable"),
    )
    expected_events = []
    for project, status, diagnostic in cases:
        result = await client.post(path, headers=admin, json={**payload, "project_key": project})
        expected = {"status": status, "gateway_request_id": request_id}
        if diagnostic:
            expected["diagnostic"] = diagnostic
        assert result.status_code == 200 and result.json() == expected
        expected_events.append({**expected, "client_id": client_id})
    assert observed == [project for project, _, _ in cases]
    events = bundle.audit_repo.for_target(agent_id, ("jira.binding.test_project",), limit=10)
    assert [json.loads(event.payload) for event in events] == expected_events[::-1]
    assert (
        await client.delete(route, headers=admin, params={"client_id": client_id})
    ).status_code == 204
    assert (await client.post(path, headers=admin, json=payload)).json() == {"status": "unbound"}
    assert len(observed) == len(cases)


async def test_employee_jira_picker_reads_only_its_private_experts_grants(
    identity_client, monkeypatch
):
    from octop.infra.enterprise_assistant import jira

    client, admin, _, server = identity_client
    employee = await server.user_manager.create(
        username="jira-picker", password="TestPass12", role="user"
    )
    owner = await auth_header(client, username=employee.username)
    agent_id = "private-jira"
    server.services.repos.agent_repo.create(agent_id=agent_id, user_id=employee.id, name="Jira")
    base = f"/api/agents/{agent_id}/chat"
    path = base + "/jira-projects"
    assert (await client.get(path, headers=admin)).status_code == 404
    missing = await client.get(path, headers=owner)
    assert missing.json() == {"status": "unbound", "projects": []}

    admin_base = "/api/admin/jira"
    endpoint = "https://mcp.example/mcp/acme/jira/modern"
    assert (
        await client.put(admin_base, headers=admin, json={"endpoint": endpoint})
    ).status_code == 204
    binding = await client.put(f"{admin_base}/bindings/{agent_id}", headers=admin, json={})
    assert binding.status_code == 200
    bound_id = binding.json()["client_id"]
    welcome = await client.get(base + "/welcome", headers=owner)
    assert welcome.status_code == 200 and welcome.json()["jira_configured"] is True

    metadata = {
        "io.enterprisemcp/invocationGranted": True,
        "io.enterprisemcp/jiraProjectGrants": ["PLAT"],
    }
    calls = 0

    async def rpc(_, agent, employee_id, method, name, params, *, expected_client_id):
        nonlocal calls
        calls += 1
        assert (agent, employee_id, method, name, expected_client_id) == (
            agent_id,
            employee.id,
            "tools/list",
            None,
            bound_id,
        )
        assert params["_meta"] == {"io.enterprisemcp/includeJiraProjectGrants": True}
        return {
            "result": {
                "tools": [
                    {
                        "name": "list_jira_issues",
                        "annotations": {"readOnlyHint": True},
                        "_meta": metadata,
                    }
                ]
            }
        }, None

    monkeypatch.setattr(jira, "jira_rpc", rpc)
    assert (await client.get(path, headers=admin)).status_code == 404
    directory = await client.get(path, headers=owner)
    assert directory.headers["cache-control"] == "no-store"
    assert directory.json() == {
        "status": "ready",
        "projects": [{"project_key": "PLAT", "issue_lookup": False, "project_listing": True}],
    }
    metadata["io.enterprisemcp/invocationGranted"] = False
    assert (await client.get(path, headers=owner)).json() == {"status": "ready", "projects": []}
    metadata.clear()
    assert (await client.get(path, headers=owner)).json() == {
        "status": "unsupported",
        "projects": [],
    }
    assert calls == 3


async def test_jira_probe_history_pages_and_projects_only_acceptance_metadata(identity_client):
    client, admin, agent_id, server = identity_client
    base = "/api/admin/jira"
    route = f"{base}/bindings/{agent_id}"
    assert (
        await client.put(
            base, headers=admin, json={"endpoint": "https://mcp.example/mcp/acme/jira/modern"}
        )
    ).status_code == 204
    bound = await client.put(route, headers=admin, json={})
    assert bound.status_code == 200
    client_id = bound.json()["client_id"]
    audit = server.services.repos.audit_repo
    request_id = "bd6ab5ac-411c-45ee-a3c9-95fb5f224e89"
    audit.user_event("older-operator", "jira.binding.test", target=agent_id)
    audit.user_event(
        "issue-operator",
        "jira.binding.test_issue",
        target=agent_id,
        payload=json.dumps(
            {
                "status": "empty",
                "diagnostic": "unknown diagnostic",
                "gateway_request_id": "raw private value",
                "client_id": "invalid client value",
            }
        ),
    )
    audit.user_event(
        "project-operator",
        "jira.binding.test_project",
        target=agent_id,
        payload=json.dumps(
            {
                "status": "unavailable",
                "diagnostic": "jira_upstream_unavailable",
                "gateway_request_id": request_id,
                "issues": [{"issue_key": "PLAT-42", "summary": "Internal title"}],
                "tools": {"get_jira_issue": "available", "list_jira_issues": "discover_only"},
                "client_id": client_id,
            }
        ),
    )
    audit.user_event("ignored-operator", "jira.binding.save", target=agent_id)
    audit.user_event("other-operator", "jira.binding.test_project", target="another-expert")

    path = route + "/test-history"
    employee = await server.user_manager.create(
        username="ordinary-history-member", password="TestPass12", role="user"
    )
    employee_auth = await auth_header(client, username=employee.username)
    assert (await client.get(path, headers=employee_auth)).status_code == 403
    assert (await client.get(path, headers=admin, params={"limit": 51})).status_code == 422
    assert (await client.get(path, headers=admin, params={"before": 2**63})).status_code == 422
    first = await client.get(path, headers=admin, params={"limit": 1})
    assert first.status_code == 200
    latest = first.json()
    assert latest["current_client_id"] == client_id
    (entry,) = latest["items"]
    assert latest["next_before"] == entry["id"]
    assert isinstance(entry["id"], str) and entry["created_at"] > 0
    assert entry == {
        "id": entry["id"],
        "created_at": entry["created_at"],
        "actor": "project-operator",
        "kind": "project",
        "status": "unavailable",
        "diagnostic": "jira_upstream_unavailable",
        "gateway_request_id": request_id,
        "tools": None,
        "client_id": client_id,
    }

    audit.user_event(
        "new-operator",
        "jira.binding.test",
        target=agent_id,
        payload=json.dumps(
            {
                "status": "ready",
                "tools": {"get_jira_issue": "available", "list_jira_issues": "Internal title"},
            }
        ),
    )
    older = await client.get(
        path, headers=admin, params={"limit": 2, "before": latest["next_before"]}
    )
    notes = older.json()
    assert notes["current_client_id"] == client_id
    assert notes["next_before"] is None
    assert [row["actor"] for row in notes["items"]] == ["issue-operator", "older-operator"]
    assert [row["kind"] for row in notes["items"]] == ["issue", "connection"]
    assert all(
        row["status"] == "unknown"
        and row["diagnostic"] is None
        and row["gateway_request_id"] is None
        and row["client_id"] is None
        for row in notes["items"]
    )
    rebound = await client.put(route, headers=admin, json={"expected_client_id": client_id})
    assert rebound.status_code == 200
    replacement = rebound.json()["client_id"]
    history = (await client.get(path, headers=admin)).json()
    assert history["current_client_id"] == replacement != client_id
    assert history["items"][1]["client_id"] == client_id
    assert (
        await client.delete(route, headers=admin, params={"client_id": replacement})
    ).status_code == 204
    history = await client.get(path, headers=admin)
    assert history.json()["current_client_id"] is None
    assert history.json()["items"][0]["tools"] is None
    assert [row["actor"] for row in history.json()["items"]] == [
        "new-operator",
        "project-operator",
        "issue-operator",
        "older-operator",
    ]
