"""Administration endpoints for EAC OA expert bindings."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from octop.api.deps import require_admin
from octop.infra.db.services import RepoBundle
from octop.infra.enterprise_assistant.expert_gateway import (
    GatewayConfigConflict,
    bind_expert,
    private_expert,
    remove_expert_binding,
)
from octop.infra.enterprise_assistant.oa import OA_SETTINGS, read_oa_settings, save_oa_endpoint
from octop.infra.identity.workloads import WorkloadIdentity
from octop.infra.knowledge.external.types import ExternalSourceError
from octop.infra.server import OctopServer
from octop.infra.users.identity import User

_admin = require_admin()


class OAEndpointChange(BaseModel):
    endpoint: str = Field(min_length=1, max_length=512)


class OABindingChange(BaseModel):
    expected_client_id: str | None = Field(default=None, max_length=42)


class OABindingView(BaseModel):
    agent_id: str
    employee_id: int
    client_id: str


class OAConfigView(BaseModel):
    endpoint: str | None
    identity_enabled: bool
    bindings: list[OABindingView]


def mount_oa_admin(
    router: APIRouter,
    server: OctopServer,
    identity: WorkloadIdentity | None,
    agent_enabled: Callable[[str], bool],
) -> None:
    settings_router = APIRouter(prefix="/api/admin/oa", tags=["admin"])

    def repos() -> RepoBundle:
        if server.services is None:
            raise HTTPException(503, "Control plane is unavailable")
        return server.services.repos

    def issuer() -> WorkloadIdentity:
        if identity is None:
            raise HTTPException(409, "Configure the workload identity issuer first")
        return identity

    @settings_router.get("", summary="Read the EAC OA endpoint and enrolled experts")
    def config(_: User = Depends(_admin)) -> OAConfigView:
        settings = read_oa_settings(repos())
        return OAConfigView(
            endpoint=settings.endpoint,
            identity_enabled=identity is not None,
            bindings=[
                OABindingView(agent_id=agent, employee_id=entry.owner_id, client_id=entry.client_id)
                for agent, entry in sorted(settings.bindings.items())
                if entry is not None
            ],
        )

    @settings_router.put("", status_code=204, summary="Save the EAC OA MCP endpoint")
    def save(body: OAEndpointChange, user: User = Depends(_admin)) -> None:
        bundle = repos()
        try:
            save_oa_endpoint(bundle, body.endpoint)
        except GatewayConfigConflict as exc:
            raise HTTPException(409, "OA settings changed. Reload and retry.") from exc
        except (ExternalSourceError, ValueError) as exc:
            raise HTTPException(422, "Enter the HTTPS EAC URL ending in /mcp/oa") from exc
        bundle.audit_repo.user_event(user.username, "oa.config.save")

    @settings_router.put("/bindings/{agent_id}", summary="Enroll a private expert for OA")
    async def bind(
        agent_id: str, body: OABindingChange, user: User = Depends(_admin)
    ) -> OABindingView:
        identity_service = issuer()
        bundle = repos()
        if private_expert(bundle, agent_id) is None or not agent_enabled(agent_id):
            raise HTTPException(404, "An enabled private employee expert is required")
        try:
            entry = await run_in_threadpool(
                bind_expert,
                bundle,
                OA_SETTINGS,
                identity_service,
                agent_id,
                user.id,
                body.expected_client_id,
            )
        except GatewayConfigConflict as exc:
            raise HTTPException(409, "OA binding changed. Reload and retry.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        bundle.audit_repo.user_event(user.username, "oa.binding.save", target=agent_id)
        if server.app_runtime is not None:
            await server.app_runtime.agent_registry.reload(agent_id)
        return OABindingView(
            agent_id=agent_id, employee_id=entry.owner_id, client_id=entry.client_id
        )

    @settings_router.delete(
        "/bindings/{agent_id}", status_code=204, summary="Revoke an OA expert binding"
    )
    def unbind(
        agent_id: str, client_id: str = Query(max_length=42), user: User = Depends(_admin)
    ) -> None:
        bundle = repos()
        try:
            remove_expert_binding(bundle, OA_SETTINGS, issuer(), agent_id, client_id)
        except GatewayConfigConflict as exc:
            raise HTTPException(409, "OA binding changed. Reload and retry.") from exc
        bundle.audit_repo.user_event(user.username, "oa.binding.remove", target=agent_id)

    router.include_router(settings_router)
