"""Octop's management adapter and OAuth endpoint for workload identity."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from octop.api.deps import require_admin
from octop.api.routers.jira_admin import mount_jira_admin
from octop.api.routers.oa_admin import mount_oa_admin
from octop.infra.enterprise_assistant.jira_config import is_eac_jira_endpoint, private_expert
from octop.infra.enterprise_assistant.oa import read_oa_settings
from octop.infra.identity.dpop import is_eac_oa_endpoint
from octop.infra.identity.workloads import (
    ASSERTION_TYPE,
    CredentialRejected,
    WorkloadIdentity,
    WorkloadPolicy,
)
from octop.infra.server import OctopServer
from octop.infra.users.identity import User

_NO_STORE = {"Cache-Control": "no-store"}
_STATUS_SECRET = re.compile(r"[A-Za-z0-9_-]{43,128}")


class _IdentityRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # Keep ticket and client assertions out of validation responses.
                return JSONResponse({"detail": "Invalid identity request"}, status_code=422)

        return handle


class Approval(BaseModel):
    agent_id: str = Field(min_length=1, max_length=128)
    audience: str = Field(min_length=1, max_length=512)


class Enrollment(BaseModel):
    client_id: str = Field(min_length=1, max_length=128)
    ticket: str = Field(min_length=1, max_length=128)
    public_key: str = Field(min_length=1, max_length=2048)
    assertion: str = Field(min_length=1, max_length=8192)


def mount_workload_identity(app: FastAPI, server: OctopServer) -> None:
    identity = WorkloadIdentity.from_environment()
    router = APIRouter(tags=["workload identity"], route_class=_IdentityRoute)
    admin = require_admin()

    @router.get("/api/identity/v1/config")
    def config(_: User = Depends(admin)) -> dict[str, Any]:
        return {"enabled": identity is not None, "issuer": identity.issuer if identity else None}

    def agent_authorization(agent_id: str) -> tuple[WorkloadPolicy | None, bool]:
        services = server.services
        if services is None:
            return None, False
        agent = services.repos.agent_repo.get(agent_id)
        if agent is None or not agent.enabled or agent.user_id is None:
            return None, True
        owner = services.user_repo.get(agent.user_id)
        if owner is None or owner.disabled:
            return None, True
        membership, removed = services.sso_repo.wecom_workload_membership(agent.user_id)
        if membership is None:
            return None, removed
        generation = hashlib.sha256(json.dumps([agent_id, agent.user_id, membership]).encode())
        return WorkloadPolicy(agent.user_id, generation.hexdigest()), False

    def agent_policy(agent_id: str) -> WorkloadPolicy | None:
        return agent_authorization(agent_id)[0]

    def agent_enabled(agent_id: str) -> bool:
        return agent_policy(agent_id) is not None

    mount_jira_admin(router, server, identity, agent_enabled)
    mount_oa_admin(router, server, identity, agent_enabled)
    if identity is None:
        app.include_router(router)
        return

    secret_file = os.environ.get("OCTOP_WORKLOAD_STATUS_SECRET_FILE")
    status_secret = Path(secret_file).read_text(encoding="ascii").strip() if secret_file else None
    if status_secret is not None and not _STATUS_SECRET.fullmatch(status_secret):
        raise ValueError("Workload status requires a dedicated high-entropy bearer secret")

    if status_secret is not None:
        expected_authorization = ("Bearer " + status_secret).encode()

        def policy_request_authorized(request: Request) -> bool:
            headers = request.headers.getlist("authorization")
            return len(headers) == 1 and hmac.compare_digest(
                headers[0].encode(), expected_authorization
            )

        @router.get("/identity/v1/workloads/{client_id}/policy", include_in_schema=False)
        def workload_policy(client_id: str, request: Request) -> JSONResponse:
            if not policy_request_authorized(request):
                return _oauth_error("invalid_client", 401)
            if not re.fullmatch(r"octop-[a-f0-9-]{36}", client_id):
                return JSONResponse({"active": False}, headers=_NO_STORE)
            info = identity.status(client_id, int(time.time()))
            policy = agent_policy(info["agent_id"]) if info and info["status"] == "active" else None
            if info and policy and is_eac_jira_endpoint(info["audience"]):
                services = server.services
                if services is None or private_expert(services.repos, info["agent_id"]) is None:
                    policy = None
            if info and policy and is_eac_oa_endpoint(info["audience"]):
                services = server.services
                binding = (
                    read_oa_settings(services.repos).active_binding(
                        services.repos, info["agent_id"]
                    )
                    if services is not None
                    else None
                )
                if (
                    binding is None
                    or binding.client_id != client_id
                    or binding.endpoint != info["audience"]
                ):
                    policy = None
            payload = (
                {"active": True, "generation": policy.generation} if policy else {"active": False}
            )
            return JSONResponse(payload, headers=_NO_STORE)

        @router.get("/identity/v1/workloads/{client_id}/revocation-state", include_in_schema=False)
        def revocation_state(client_id: str, request: Request) -> JSONResponse:
            if not policy_request_authorized(request):
                return _oauth_error("invalid_client", 401)
            if not re.fullmatch(r"octop-[a-f0-9-]{36}", client_id):
                return _oauth_error("temporarily_unavailable", 503)
            info = identity.status(client_id, int(time.time()))
            if info and info["status"] == "revoked":
                return JSONResponse({"active": False}, headers=_NO_STORE)
            if info and info["status"] == "active":
                policy, revoked = agent_authorization(info["agent_id"])
                if revoked:
                    return JSONResponse({"active": False}, headers=_NO_STORE)
                if policy:
                    return JSONResponse(
                        {"active": True, "generation": policy.generation}, headers=_NO_STORE
                    )
            return _oauth_error("temporarily_unavailable", 503)

    @router.post("/api/identity/v1/agent-enrollment-tickets", status_code=201)
    def approve(body: Approval, user: User = Depends(admin)) -> JSONResponse:
        if not agent_enabled(body.agent_id):
            raise HTTPException(404, "Enabled agent not found")
        try:
            ticket = identity.approve(body.agent_id, body.audience, user.id, int(time.time()))
        except ValueError as exc:
            raise HTTPException(422, "A single HTTPS resource audience is required") from exc
        return JSONResponse(ticket, status_code=201, headers=_NO_STORE)

    @router.get("/api/identity/v1/workloads")
    def list_workloads(
        _: User = Depends(admin),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
    ) -> list[dict[str, Any]]:
        rows = identity.list(int(time.time()), offset=offset, limit=limit)
        for row in rows:
            if row["status"] == "active" and not agent_enabled(row["agent_id"]):
                row["status"] = "agent_disabled"
        return rows

    @router.get("/api/identity/v1/workloads/{client_id}")
    def status(client_id: str, _: User = Depends(admin)) -> dict[str, Any]:
        info = identity.status(client_id, int(time.time()))
        if info is None:
            raise HTTPException(404, "Workload not found")
        if info["status"] == "active" and not agent_enabled(info["agent_id"]):
            info["status"] = "agent_disabled"
        return info

    @router.delete("/api/identity/v1/workloads/{client_id}", status_code=204)
    def revoke(client_id: str, _: User = Depends(admin)) -> None:
        if not identity.revoke(client_id, int(time.time())):
            raise HTTPException(404, "Workload not found")

    @router.get("/identity/.well-known/jwks.json")
    def jwks() -> JSONResponse:
        return JSONResponse(identity.jwks(), headers=_NO_STORE)

    @router.post("/identity/v1/agent-enrollments", status_code=201)
    def enroll(body: Enrollment) -> JSONResponse:
        try:
            identity.enroll(
                body.client_id,
                body.ticket,
                body.public_key,
                body.assertion,
                int(time.time()),
                agent_enabled,
            )
        except CredentialRejected as exc:
            raise HTTPException(401, "Enrollment credentials rejected") from exc
        return JSONResponse(
            {"client_id": body.client_id, "token_endpoint": identity.token_endpoint},
            status_code=201,
            headers=_NO_STORE,
        )

    @router.post("/identity/v1/token")
    async def token(request: Request) -> JSONResponse:
        form_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if form_type != "application/x-www-form-urlencoded":
            return _oauth_error("invalid_request", 400)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 12_288:
                return _oauth_error("invalid_request", 400)
            raw.extend(chunk)
        try:
            form = parse_qs(raw.decode("ascii"), max_num_fields=8, strict_parsing=True)
        except ValueError:
            return _oauth_error("invalid_request", 400)
        expected = {"grant_type", "client_id", "client_assertion_type", "client_assertion"}
        if set(form) != expected or any(len(values) != 1 for values in form.values()):
            return _oauth_error("invalid_request", 400)
        if form["grant_type"][0] != "client_credentials":
            return _oauth_error("unsupported_grant_type", 400)
        if form["client_assertion_type"][0] != ASSERTION_TYPE:
            return _oauth_error("invalid_client", 401)
        client_id, assertion = form["client_id"][0], form["client_assertion"][0]
        proofs = request.headers.getlist("dpop")
        if len(client_id) > 128 or len(assertion) > 8192:
            return _oauth_error("invalid_request", 400)
        if len(proofs) > 1 or proofs and len(proofs[0]) > 4096:
            return _oauth_error("invalid_request", 400)
        try:
            result = await run_in_threadpool(
                identity.exchange,
                client_id,
                assertion,
                int(time.time()),
                agent_policy,
                proofs[0] if proofs else None,
            )
        except CredentialRejected:
            return _oauth_error("invalid_client", 401)
        return JSONResponse(result, headers=_NO_STORE)

    app.include_router(router)


def _oauth_error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=_NO_STORE)
