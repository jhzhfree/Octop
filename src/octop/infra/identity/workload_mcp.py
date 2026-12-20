"""Short-lived workload authentication and Modern MCP transport."""

from __future__ import annotations

import json
import re
import ssl
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from .dpop import make_proof
from .workloads import ASSERTION_TYPE

_PROTOCOL = "2026-07-28"
_MAX_REPLY = 65536


class GatewayUnavailable(Exception):
    """The gateway response cannot establish the current operation state."""


class GatewayHttpError(GatewayUnavailable):
    """An unsuccessful HTTP response, without remote response content."""

    def __init__(self, status: int) -> None:
        self.status = status


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    on_headers: Callable[[httpx.Headers], None] | None = None,
    **options: Any,
) -> dict[str, Any]:
    try:
        async with client.stream("POST", url, **options) as response:
            if on_headers is not None:
                on_headers(response.headers)
            if not response.is_success:
                raise GatewayHttpError(response.status_code)
            content = bytearray()
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > _MAX_REPLY:
                    raise GatewayUnavailable()
                content.extend(chunk)
            result = json.loads(content)
    except (httpx.HTTPError, ValueError) as exc:
        raise GatewayUnavailable() from exc
    if not isinstance(result, dict):
        raise GatewayUnavailable()
    return result


@asynccontextmanager
async def authorized_workload(
    issuer: str,
    client_id: str,
    signing_key_file: str,
    ca_file: str | None,
    employee_id: int | None,
    *,
    agent_id: str | None = None,
    resource: str | None = None,
    private_key: bytes | None = None,
    dpop_key: rsa.RSAPrivateKey | None = None,
    post: Callable[..., Awaitable[dict[str, Any]]] = post_json,
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    endpoint = issuer + "/v1/token"
    context = ssl.create_default_context(cafile=ca_file)
    if dpop_key is not None:
        key: bytes | rsa.RSAPrivateKey = dpop_key
    else:
        key = Path(signing_key_file).read_bytes() if private_key is None else private_key
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": client_id,
        "sub": client_id,
        "aud": endpoint,
        "iat": now,
        "exp": now + 30,
        "jti": uuid.uuid4().hex,
    }
    if employee_id is not None:
        claims["employee_id"] = employee_id
    if agent_id is not None:
        claims["agent_id"] = agent_id
    if resource is not None:
        claims["resource"] = resource
    try:
        assertion = jwt.encode(claims, key, algorithm="RS256")
    except jwt.PyJWTError as exc:
        raise GatewayUnavailable() from exc
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(20, connect=5),
        follow_redirects=False,
        trust_env=False,
        verify=context,
    ) as client:
        token_body = await post(
            client,
            endpoint,
            **({"headers": {"DPoP": make_proof(dpop_key, endpoint)}} if dpop_key else {}),
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_assertion_type": ASSERTION_TYPE,
                "client_assertion": assertion,
            },
        )
        access = token_body.get("access_token")
        if (
            token_body.get("token_type") != ("DPoP" if dpop_key else "Bearer")
            or not isinstance(access, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", access)
        ):
            raise GatewayUnavailable()
        yield client, access


async def eac_rpc(
    client: httpx.AsyncClient,
    endpoint: str,
    access: str,
    method: str,
    params: dict[str, Any],
    *,
    dpop_key: rsa.RSAPrivateKey | None = None,
    post: Callable[..., Awaitable[dict[str, Any]]] = post_json,
) -> dict[str, Any]:
    call_id = uuid.uuid4().hex
    reply = await post(
        client,
        endpoint,
        headers={
            "Authorization": f"{'DPoP' if dpop_key else 'Bearer'} {access}",
            **({"DPoP": make_proof(dpop_key, endpoint, access)} if dpop_key else {}),
            "MCP-Protocol-Version": "2025-11-25",
            "Accept": "application/json, text/event-stream",
        },
        json={"jsonrpc": "2.0", "id": call_id, "method": method, "params": params},
    )
    if reply.get("jsonrpc") != "2.0" or reply.get("id") != call_id:
        raise GatewayUnavailable()
    return reply


async def modern_rpc(
    client: httpx.AsyncClient,
    endpoint: str,
    access: str,
    method: str,
    name: str | None,
    params: dict[str, Any],
    *,
    post: Callable[..., Awaitable[dict[str, Any]]] = post_json,
) -> dict[str, Any]:
    call_id = uuid.uuid4().hex
    reply = await post(
        client,
        endpoint,
        headers={
            "Authorization": f"Bearer {access}",
            "Mcp-Method": method,
            **({"Mcp-Name": name} if name is not None else {}),
            "MCP-Protocol-Version": _PROTOCOL,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": call_id,
            "method": method,
            "params": {
                **params,
                "_meta": {
                    **params.get("_meta", {}),
                    "io.modelcontextprotocol/protocolVersion": _PROTOCOL,
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            },
        },
    )
    if reply.get("jsonrpc") != "2.0" or reply.get("id") != call_id:
        raise GatewayUnavailable()
    return reply
