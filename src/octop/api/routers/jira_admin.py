"""Administrator-managed Jira gateway and private expert bindings."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from octop.api.deps import require_admin
from octop.infra.db.services import RepoBundle
from octop.infra.enterprise_assistant.jira import (
    JiraDiagnostic,
    JiraIssueProbeStatus,
    JiraProbeStatus,
    JiraProjectProbeStatus,
    JiraToolPermissions,
    jira_binding_client_id,
    probe_jira,
    probe_jira_issue,
    probe_jira_project,
    valid_jira_issue,
    valid_jira_project,
)
from octop.infra.enterprise_assistant.jira_config import (
    JiraConfigConflict,
    JiraRegistrationState,
    bind_jira_expert,
    jira_registration_state,
    legacy_jira,
    private_expert,
    read_jira_settings,
    remove_jira_binding,
    save_jira_endpoint,
    valid_jira_client_id,
)
from octop.infra.enterprise_assistant.jira_history import (
    CONNECTION_PROBE_ACTION,
    ISSUE_PROBE_ACTION,
    PROJECT_PROBE_ACTION,
    JiraProbeHistory,
    read_jira_probe_history,
)
from octop.infra.identity.workloads import WorkloadIdentity
from octop.infra.knowledge.external.types import ExternalSourceError
from octop.infra.server import OctopServer
from octop.infra.users.identity import User

_admin = require_admin()


class ExpertChoice(BaseModel):
    agent_id: str
    name: str
    owner: str


class BindingView(BaseModel):
    agent_id: str
    client_id: str | None
    source: Literal["managed", "server"]
    status: Literal["configured", "rebind_required", "removed"]
    identity_status: (
        JiraRegistrationState | Literal["expert_unavailable", "directory_blocked"] | None
    ) = Field(
        default=None,
        description="Local registration and employee eligibility for the configured binding",
    )


class JiraConfigView(BaseModel):
    identity_enabled: bool
    endpoint: str | None
    server_endpoint: str | None
    server_error: bool
    experts: list[ExpertChoice]
    bindings: list[BindingView]


class EndpointChange(BaseModel):
    endpoint: str = Field(min_length=1, max_length=512)


class BindingChange(BaseModel):
    expected_client_id: str | None = Field(default=None, max_length=42)


class ProbeDetails(BaseModel):
    diagnostic: JiraDiagnostic | None = Field(default=None, description="Recognized failure stage")
    gateway_request_id: str | None = Field(
        default=None, description="Gateway request ID for correlating audit records"
    )


class ProbeView(ProbeDetails):
    status: JiraProbeStatus
    tools: JiraToolPermissions | None = None


class ProjectProbeRequest(BaseModel):
    project_key: str = Field(min_length=1, max_length=32)
    expected_client_id: str = Field(min_length=1, max_length=42)


class IssueProbeRequest(ProjectProbeRequest):
    issue_key: str = Field(min_length=1, max_length=51)


class IssueProbeView(ProbeDetails):
    status: JiraIssueProbeStatus


class ProjectProbeView(ProbeDetails):
    status: JiraProjectProbeStatus


def mount_jira_admin(
    router: APIRouter,
    server: OctopServer,
    identity: WorkloadIdentity | None,
    agent_enabled: Callable[[str], bool],
) -> None:
    settings_router = APIRouter(prefix="/api/admin/jira", tags=["admin"])

    def repos() -> RepoBundle:
        if server.services is None:
            raise HTTPException(503, "Control plane is unavailable")
        return server.services.repos

    def workload_identity() -> WorkloadIdentity:
        if identity is None:
            raise HTTPException(409, "Configure the workload identity issuer first")
        return identity

    def record(user: User, action: str, target: str | None = None) -> None:
        repos().audit_repo.user_event(user.username, action, target=target)

    def probe_owner(agent_id: str) -> tuple[RepoBundle, int]:
        workload_identity()
        bundle = repos()
        expert = private_expert(bundle, agent_id)
        if expert is None or expert.user_id is None:
            raise HTTPException(404, "An enabled private employee expert is required")
        return bundle, expert.user_id

    def probe_client_id(
        bundle: RepoBundle, agent_id: str, expected_client_id: str | None
    ) -> str | None:
        client_id = jira_binding_client_id(bundle, agent_id)
        if client_id is not None and expected_client_id not in (None, client_id):
            raise HTTPException(409, "Jira binding changed. Reload and retry.")
        return client_id

    def record_probe(
        bundle: RepoBundle,
        user: User,
        action: str,
        agent_id: str,
        client_id: str | None,
        response: ProbeView | IssueProbeView | ProjectProbeView,
    ) -> None:
        payload = response.model_dump(mode="json", exclude_none=True)
        if (
            valid_jira_client_id(client_id)
            and response.status != "unbound"
            and response.diagnostic != "configuration_error"
        ):
            payload["client_id"] = client_id
        bundle.audit_repo.user_event(
            user.username, action, target=agent_id, payload=json.dumps(payload)
        )

    @settings_router.get("", summary="Read Jira gateway configuration and expert bindings")
    def get_config(_: User = Depends(_admin)) -> JiraConfigView:
        bundle = repos()
        settings = read_jira_settings(bundle)
        server_error = False
        try:
            server_endpoint, legacy = legacy_jira()
        except (OSError, ValueError, RecursionError):
            server_endpoint, legacy = None, {}
            server_error = True
        bindings = [
            BindingView(
                agent_id=expert,
                client_id=binding.client_id if binding else None,
                source="managed",
                status="removed"
                if binding is None
                else ("configured" if binding.endpoint == settings.endpoint else "rebind_required"),
            )
            for expert, binding in settings.bindings.items()
        ]
        bindings.extend(
            BindingView(agent_id=expert, client_id=entry[0], source="server", status="configured")
            for expert, entry in legacy.items()
            if expert not in settings.bindings
        )
        experts = []
        expert_ids = {}
        for agent in bundle.agent_repo.list_all(include_disabled=False):
            expert = private_expert(bundle, agent.agent_id)
            if expert is not None and expert.user_id is not None:
                owner = bundle.user_repo.get(expert.user_id)
                if owner is not None:
                    expert_ids[expert.agent_id] = expert.user_id
                    experts.append(
                        ExpertChoice(
                            agent_id=expert.agent_id, name=expert.name, owner=owner.username
                        )
                    )
        configured = [
            (row, row.client_id) for row in bindings if row.status == "configured" and row.client_id
        ]
        if identity is not None and configured:
            try:
                registrations = identity.statuses(
                    {client_id for _, client_id in configured}, int(time.time())
                )
            except sqlite3.Error:
                registrations = None
            for row, client_id in configured:
                bound = settings.bindings.get(row.agent_id)
                owner_id = expert_ids.get(row.agent_id)
                endpoint = settings.endpoint if bound else server_endpoint
                if owner_id is None or (bound is not None and owner_id != bound.owner_id):
                    row.identity_status = "expert_unavailable"
                elif registrations is None:
                    row.identity_status = "unavailable"
                elif endpoint is not None:
                    state = jira_registration_state(
                        registrations.get(client_id), row.agent_id, endpoint
                    )
                    row.identity_status = (
                        "directory_blocked"
                        if state == "active" and not agent_enabled(row.agent_id)
                        else state
                    )
        return JiraConfigView(
            identity_enabled=identity is not None,
            endpoint=settings.endpoint,
            server_endpoint=server_endpoint,
            server_error=server_error,
            experts=experts,
            bindings=sorted(bindings, key=lambda binding: binding.agent_id),
        )

    @settings_router.put("", status_code=204, summary="Save the managed Modern MCP service address")
    def put_config(body: EndpointChange, user: User = Depends(_admin)) -> None:
        try:
            save_jira_endpoint(repos(), body.endpoint)
        except JiraConfigConflict as exc:
            raise HTTPException(409, "Jira settings changed. Reload and retry.") from exc
        except (ExternalSourceError, ValueError) as exc:
            raise HTTPException(422, "Enter a complete HTTPS Modern MCP address") from exc
        record(user, "jira.config.save")

    @settings_router.put(
        "/bindings/{agent_id}", summary="Register a Jira workload for a private expert"
    )
    async def bind(agent_id: str, body: BindingChange, user: User = Depends(_admin)) -> BindingView:
        issuer = workload_identity()
        bundle = repos()
        if private_expert(bundle, agent_id) is None or not agent_enabled(agent_id):
            raise HTTPException(404, "An enabled private employee expert is required")
        try:
            entry = await run_in_threadpool(
                bind_jira_expert, bundle, issuer, agent_id, user.id, body.expected_client_id
            )
        except JiraConfigConflict as exc:
            raise HTTPException(409, "Jira binding changed. Reload and retry.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        record(user, "jira.binding.save", agent_id)
        if server.app_runtime is not None:
            await server.app_runtime.agent_registry.reload(agent_id)
        return BindingView(
            agent_id=agent_id, client_id=entry.client_id, source="managed", status="configured"
        )

    @settings_router.delete(
        "/bindings/{agent_id}", status_code=204, summary="Remove a managed Jira expert binding"
    )
    def unbind(
        agent_id: str, client_id: str = Query(max_length=42), user: User = Depends(_admin)
    ) -> None:
        try:
            remove_jira_binding(repos(), workload_identity(), agent_id, client_id)
        except JiraConfigConflict as exc:
            raise HTTPException(409, "Jira binding changed. Reload and retry.") from exc
        record(user, "jira.binding.remove", agent_id)

    @settings_router.get(
        "/bindings/{agent_id}/test-history",
        summary="Read an expert's Jira acceptance history",
        description="Lists acceptance metadata and the tested client for each record, newest first. The current client is resolved separately from Jira configuration.",
    )
    def test_history(
        agent_id: str,
        before: int | None = Query(default=None, gt=0, le=2**63 - 1),
        limit: int = Query(default=20, ge=1, le=50),
        _: User = Depends(_admin),
    ) -> JiraProbeHistory:
        bundle = repos()
        client_id = (
            jira_binding_client_id(bundle, agent_id) if private_expert(bundle, agent_id) else None
        )
        return read_jira_probe_history(
            bundle.audit_repo,
            agent_id,
            limit=limit,
            before_id=before,
            current_client_id=client_id if valid_jira_client_id(client_id) else None,
        )

    @settings_router.post(
        "/bindings/{agent_id}/test",
        summary="Test Jira tool discovery as the bound expert",
        description="With include_tools, reports discovery and invocation grants for both Jira tools.",
        response_model_exclude_none=True,
    )
    async def test_binding(
        agent_id: str,
        expected_client_id: str | None = Query(default=None, max_length=42),
        include_tools: bool = Query(default=False),
        user: User = Depends(_admin),
    ) -> ProbeView:
        bundle, owner_id = probe_owner(agent_id)
        client_id = probe_client_id(bundle, agent_id, expected_client_id)
        try:
            result = await probe_jira(
                bundle,
                agent_id,
                owner_id,
                client_id or expected_client_id,
                include_tools=include_tools,
            )
        except JiraConfigConflict as exc:
            raise HTTPException(409, "Jira binding changed. Reload and retry.") from exc
        response = ProbeView(
            status=result.status,
            diagnostic=result.diagnostic,
            gateway_request_id=result.gateway_request_id,
            tools=result.tools,
        )
        record_probe(bundle, user, CONNECTION_PROBE_ACTION, agent_id, client_id, response)
        return response

    @settings_router.post(
        "/bindings/{agent_id}/test-issue",
        summary="Verify read access to a sample Jira issue as the bound expert",
        response_model_exclude_none=True,
    )
    async def test_issue(
        agent_id: str, body: IssueProbeRequest, user: User = Depends(_admin)
    ) -> IssueProbeView:
        bundle, owner_id = probe_owner(agent_id)
        if not valid_jira_issue(body.project_key, body.issue_key):
            raise HTTPException(422, "Use a Jira issue key in the specified project")
        client_id = probe_client_id(bundle, agent_id, body.expected_client_id)
        try:
            result = await probe_jira_issue(
                bundle,
                agent_id,
                owner_id,
                body.project_key,
                body.issue_key,
                body.expected_client_id,
            )
        except JiraConfigConflict as exc:
            raise HTTPException(409, "Jira binding changed. Reload and retry.") from exc
        response = IssueProbeView(
            status=result.status,
            diagnostic=result.diagnostic,
            gateway_request_id=result.gateway_request_id,
        )
        record_probe(bundle, user, ISSUE_PROBE_ACTION, agent_id, client_id, response)
        return response

    @settings_router.post(
        "/bindings/{agent_id}/test-project",
        summary="Verify Jira issue listing for a project as the bound expert",
        description="Runs one read-only list request. Returns the result of the check and a gateway request ID when available.",
        response_model_exclude_none=True,
    )
    async def test_project(
        agent_id: str, body: ProjectProbeRequest, user: User = Depends(_admin)
    ) -> ProjectProbeView:
        bundle, owner_id = probe_owner(agent_id)
        if not valid_jira_project(body.project_key):
            raise HTTPException(422, "Use a valid Jira project key")
        client_id = probe_client_id(bundle, agent_id, body.expected_client_id)
        try:
            result = await probe_jira_project(
                bundle, agent_id, owner_id, body.project_key, body.expected_client_id
            )
        except JiraConfigConflict as exc:
            raise HTTPException(409, "Jira binding changed. Reload and retry.") from exc
        response = ProjectProbeView(
            status=result.status,
            diagnostic=result.diagnostic,
            gateway_request_id=result.gateway_request_id,
        )
        record_probe(bundle, user, PROJECT_PROBE_ACTION, agent_id, client_id, response)
        return response

    router.include_router(settings_router)
