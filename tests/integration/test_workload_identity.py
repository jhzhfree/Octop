"""Workload registration, token issuance and revocation through Octop."""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from octop.infra.identity.workloads import ASSERTION_TYPE
from tests.support.app import octop_client
from tests.support.auth import auth_header, bootstrap_admin

ISSUER = "https://octop.example/identity"
RESOURCE = "https://mcp.example/mcp/acme/procurement/legacy"
APPROVAL = "/api/identity/v1/agent-enrollment-tickets"
ENROLL = "/identity/v1/agent-enrollments"
TOKEN = "/identity/v1/token"


@pytest.fixture
async def identity_client(
    tmp_octop_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, dict[str, str], str]]:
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
    async with octop_client(tmp_octop_home) as (client, _):
        await bootstrap_admin(client, tmp_octop_home)
        auth = await auth_header(client)
        agents = (await client.get("/api/agents", headers=auth)).json()
        yield client, auth, agents[0]["agent_id"]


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
    client, auth, agent_id = identity_client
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
