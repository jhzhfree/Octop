"""Fixed procurement operation using a deployment or an employee workload key."""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import jwt

from octop.infra.identity.workloads import ASSERTION_TYPE
from octop.infra.knowledge.external.http import validate_endpoint

_TOOL = "create_purchase_requisition"
_STATUS_URI = "emp://write-requests/status?key="
_PROTOCOL = "2026-07-28"
_CENTER = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,63}")
_RESULTS = {
    "WRITE_APPROVAL_REQUIRED": "PENDING",
    "WRITE_EXECUTING": "EXECUTING",
    "WRITE_REJECTED": "REJECTED",
    "WRITE_EXPIRED": "EXPIRED",
    "WRITE_OUTCOME_UNKNOWN": "UNKNOWN",
    "WRITE_RECONCILED": "RECONCILED",
    "WRITE_KEY_CONFLICT": "CONFLICT",
    "WRITE_REQUEST_STALE": "STALE",
}
_MAX_REPLY = 65536
_DELEGATION_STATES = frozenset(
    {"DISABLED", "BLOCKED", "REQUIRED", "AWAITING_ERP", "ACTIVE", "RENEWABLE", "EXPIRED", "REVOKED"}
)
_OBSERVED_STATES = frozenset(
    {
        "PENDING",
        "APPROVED",
        "REJECTED",
        "EXECUTING",
        "SUCCEEDED",
        "UNKNOWN",
        "RECONCILED",
        "EXPIRED",
        "STALE",
    }
)


class GatewayUnavailable(Exception):
    """The gateway response cannot establish the current workflow state."""


class DelegationRequired(Exception):
    """The gateway denied the employee account or its resource scope."""


@dataclass(frozen=True)
class ProcurementObservation:
    state: str
    approval_id: str
    receipt: dict[str, str] | None
    reconciliation: str | None


@dataclass(frozen=True)
class ProcurementDelegation:
    state: str
    account: str | None = None
    expires_at: str | None = None
    authorization_url: str | None = None
    provider_revoked: bool | None = None
    provider_revocation: str | None = None


@dataclass(frozen=True)
class ProcurementGateway:
    endpoint: str
    issuer: str
    client_id: str
    signing_key_file: str
    access_file: str
    ca_file: str | None
    employee_id: int | None = None

    @classmethod
    def configured(cls, user_id: int) -> ProcurementGateway | None:
        endpoint = os.getenv("OCTOP_PROCUREMENT_MCP_ENDPOINT", "")
        if not endpoint:
            return None
        issuer = validate_endpoint(os.getenv("OCTOP_WORKLOAD_ISSUER", ""))
        endpoint = validate_endpoint(endpoint)
        employee_file = os.getenv("OCTOP_PROCUREMENT_EMPLOYEE_FILE", "")
        if employee_file:
            enrollment = _employee_enrollment(employee_file, user_id)
            if enrollment is None:
                return None
            client_id, key = enrollment
        else:
            client_id = os.getenv("OCTOP_PROCUREMENT_CLIENT_ID", "")
            key = os.getenv("OCTOP_PROCUREMENT_CLIENT_KEY_FILE", "")
        access = os.getenv("OCTOP_PROCUREMENT_ACCESS_FILE", "")
        if (
            not issuer.endswith("/identity")
            or not endpoint.endswith("/modern")
            or not _client_id(client_id)
            or not key
            or not access
        ):
            raise ValueError("Incomplete procurement gateway configuration")
        return cls(
            endpoint,
            issuer,
            client_id,
            key,
            access,
            os.getenv("OCTOP_PROCUREMENT_CA_FILE"),
            user_id if employee_file else None,
        )

    @property
    def fingerprint(self) -> str:
        fields = [self.endpoint, self.issuer, self.client_id, _TOOL]
        return hashlib.sha256(json.dumps(fields).encode()).hexdigest()

    def allowed_centers(self, user_id: int) -> list[str]:
        with Path(self.access_file).open("rb") as stream:
            payload = stream.read(_MAX_REPLY + 1)
        if len(payload) > _MAX_REPLY:
            raise ValueError("Procurement access configuration is too large")
        directory = json.loads(payload)
        if not isinstance(directory, dict):
            raise ValueError("Invalid procurement access configuration")
        allowed = directory.get(str(user_id), [])
        if not isinstance(allowed, list) or any(
            not isinstance(center, str) or not _CENTER.fullmatch(center) for center in allowed
        ):
            raise ValueError("Invalid cost center configuration")
        return sorted(set(allowed))

    async def run(self, arguments: dict[str, Any]) -> tuple[str, str | None, dict[str, str] | None]:
        reply = await self._rpc("tools/call", _TOOL, {"name": _TOOL, "arguments": arguments})
        result = reply.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("structuredContent"), dict):
            raise GatewayUnavailable()
        data = result["structuredContent"]
        if result.get("isError") is True:
            if data.get("code") in (
                "EMPLOYEE_DELEGATION_REQUIRED",
                "EMPLOYEE_OAUTH_REQUIRED",
                "EMPLOYEE_OAUTH_EXPIRED",
            ):
                raise DelegationRequired()
            state = _RESULTS.get(data.get("code")) if isinstance(data.get("code"), str) else None
            if state is None:
                raise GatewayUnavailable()
            return state, _uuid(data.get("write_request_id")), None
        return "SUCCEEDED", None, _receipt(data, arguments["asset_id"])

    async def status(self, request_key: str, asset: str) -> ProcurementObservation | None:
        uri = _STATUS_URI + request_key
        reply = await self._rpc("resources/read", uri, {"uri": uri})
        error = reply.get("error")
        if isinstance(error, dict) and error.get("code") == -32002:
            return None
        result = reply.get("result")
        contents = result.get("contents") if isinstance(result, dict) else None
        if (
            not isinstance(contents, list)
            or len(contents) != 1
            or not isinstance(contents[0], dict)
        ):
            raise GatewayUnavailable()
        content = contents[0]
        if (
            content.get("uri") != uri
            or content.get("mimeType") != "application/json"
            or not isinstance(content.get("text"), str)
        ):
            raise GatewayUnavailable()
        try:
            observed = json.loads(content["text"])
        except ValueError as exc:
            raise GatewayUnavailable() from exc
        if (
            not isinstance(observed, dict)
            or observed.get("asset") != asset
            or observed.get("tool") != _TOOL
        ):
            raise GatewayUnavailable()
        approval = _uuid(observed.get("id"))
        state = observed.get("state")
        reconciliation = observed.get("reconciliation")
        if not approval or not isinstance(state, str) or state not in _OBSERVED_STATES:
            raise GatewayUnavailable()
        if state == "RECONCILED":
            if reconciliation not in ("APPLIED", "NOT_APPLIED"):
                raise GatewayUnavailable()
        elif reconciliation is not None:
            raise GatewayUnavailable()
        receipt = observed.get("receipt")
        if receipt is not None and state != "SUCCEEDED":
            raise GatewayUnavailable()
        return ProcurementObservation(
            state,
            approval,
            _receipt(receipt, asset) if receipt is not None else None,
            reconciliation,
        )

    async def delegation(
        self, action: str, state: str | None, code: str | None
    ) -> ProcurementDelegation:
        if self.employee_id is None:
            return ProcurementDelegation("DISABLED")
        async with self._authorized() as (client, access):
            reply = await _post(
                client,
                self.endpoint + "/employee-delegation",
                headers={"Authorization": f"Bearer {access}", "Accept": "application/json"},
                json={"tool": _TOOL, "action": action, "state": state, "code": code},
            )
        result = reply.get("state")
        account = reply.get("account")
        expires = reply.get("expiresAt")
        url = reply.get("authorizationUrl")
        revoked = reply.get("providerRevoked")
        revocation = reply.get("providerRevocation")
        if (
            not isinstance(result, str)
            or result not in _DELEGATION_STATES
            or (account is not None and (not isinstance(account, str) or len(account) > 64))
            or (expires is not None and (not isinstance(expires, str) or len(expires) > 40))
            or (revoked is not None and not isinstance(revoked, bool))
            or (
                revocation is not None
                and (
                    not isinstance(revocation, str)
                    or revocation not in {"PENDING", "CONFIRMED", "ATTENTION"}
                )
            )
        ):
            raise GatewayUnavailable()
        if action == "START" and result == "AWAITING_ERP":
            if (
                not isinstance(url, str)
                or len(url) > 2048
                or any(c.isspace() or c == "\\" for c in url)
            ):
                raise GatewayUnavailable()
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username is not None
                or parsed.fragment
            ):
                raise GatewayUnavailable()
        elif url is not None:
            raise GatewayUnavailable()
        return ProcurementDelegation(result, account, expires, url, revoked, revocation)

    @asynccontextmanager
    async def _authorized(self) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
        token_endpoint = self.issuer + "/v1/token"
        context = ssl.create_default_context(cafile=self.ca_file)
        key = Path(self.signing_key_file).read_bytes()
        now = int(time.time())
        ownership = {"employee_id": self.employee_id} if self.employee_id is not None else {}
        try:
            assertion = jwt.encode(
                {
                    "iss": self.client_id,
                    "sub": self.client_id,
                    "aud": token_endpoint,
                    "iat": now,
                    "exp": now + 30,
                    "jti": uuid.uuid4().hex,
                    **ownership,
                },
                key,
                algorithm="RS256",
            )
        except jwt.PyJWTError as exc:
            raise GatewayUnavailable() from exc
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(20, connect=5),
            follow_redirects=False,
            trust_env=False,
            verify=context,
        ) as client:
            token_body = await _post(
                client,
                token_endpoint,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_assertion_type": ASSERTION_TYPE,
                    "client_assertion": assertion,
                },
            )
            access = token_body.get("access_token")
            if (
                token_body.get("token_type") != "Bearer"
                or not isinstance(access, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", access)
            ):
                raise GatewayUnavailable()
            yield client, access

    async def _rpc(self, method: str, name: str, params: dict[str, Any]) -> dict[str, Any]:
        async with self._authorized() as (client, access):
            call_id = uuid.uuid4().hex
            reply = await _post(
                client,
                self.endpoint,
                headers={
                    "Authorization": f"Bearer {access}",
                    "Mcp-Method": method,
                    "Mcp-Name": name,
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
                            "io.modelcontextprotocol/protocolVersion": _PROTOCOL,
                            "io.modelcontextprotocol/clientCapabilities": {},
                        },
                    },
                },
            )
        if reply.get("jsonrpc") != "2.0" or reply.get("id") != call_id:
            raise GatewayUnavailable()
        return reply


def _receipt(data: Any, asset: str) -> dict[str, str]:
    if not isinstance(data, dict) or data.get("asset_id") != asset:
        raise GatewayUnavailable()
    requisition_id = data.get("requisition_id")
    status = data.get("status")
    if (
        not isinstance(requisition_id, str)
        or not 1 <= len(requisition_id) <= 128
        or not isinstance(status, str)
        or not 1 <= len(status) <= 32
    ):
        raise GatewayUnavailable()
    return {"requisition_id": requisition_id, "status": status}


def _client_id(value: str) -> bool:
    return value.startswith("octop-") and _uuid(value[6:]) == value[6:]


def _employee_enrollment(filename: str, user_id: int) -> tuple[str, str] | None:
    with Path(filename).open("rb") as stream:
        payload = stream.read(_MAX_REPLY + 1)
    if len(payload) > _MAX_REPLY:
        raise ValueError("Employee procurement enrollment file is too large")
    directory = json.loads(payload, object_pairs_hook=_unique_object)
    if not isinstance(directory, dict):
        raise ValueError("Invalid employee procurement enrollment file")
    client_ids, key_files = set(), set()
    selection = None
    for employee, config in directory.items():
        if not re.fullmatch(r"[1-9][0-9]{0,18}", employee) or not isinstance(config, dict):
            raise ValueError("Invalid employee procurement enrollment")
        client_id = config.get("client_id")
        key_file = config.get("key_file")
        if (
            config.keys() != {"client_id", "key_file"}
            or not isinstance(client_id, str)
            or not _client_id(client_id)
            or not isinstance(key_file, str)
            or not Path(key_file).is_absolute()
            or client_id in client_ids
            or key_file in key_files
        ):
            raise ValueError("Invalid or shared employee procurement enrollment")
        client_ids.add(client_id)
        key_files.add(key_file)
        if employee == str(user_id):
            selection = (client_id, key_file)
    return selection


def _unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate employee procurement configuration key")
    return result


def _uuid(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


async def _post(client: httpx.AsyncClient, url: str, **options: Any) -> dict[str, Any]:
    try:
        async with client.stream("POST", url, **options) as response:
            response.raise_for_status()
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
