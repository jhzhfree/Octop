"""Employee-owned procurement requests and explicit advancement."""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from octop.api.deps import current_user, get_server, require_database
from octop.infra.knowledge.external.types import ExternalSourceError
from octop.infra.procurement.gateway import (
    DelegationRequired,
    GatewayUnavailable,
    ProcurementDelegation,
    ProcurementGateway,
)
from octop.infra.procurement.repo import REFRESHABLE, TERMINAL, ProcurementRequests, public_request
from octop.infra.server import OctopServer
from octop.infra.users.identity import User

router = APIRouter()


class _DelegationRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(
                    {"detail": "Invalid ERP authorization request"}, status_code=422
                )

        return handle


delegation_router = APIRouter(route_class=_DelegationRoute)


class ProcurementDraft(BaseModel):
    cost_center: str = Field(min_length=1, max_length=64)
    item_code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    quantity: int = Field(ge=1, le=10_000, strict=True)
    amount_minor: int = Field(ge=1, le=1_000_000_000, strict=True)
    reason: str = Field(min_length=1, max_length=256)


class DelegationRequest(BaseModel):
    action: Literal["STATUS", "START", "COMPLETE", "REVOKE"]
    state: str | None = Field(default=None, max_length=128)
    code: str | None = Field(default=None, max_length=4096)


def _config(user: User) -> tuple[ProcurementGateway | None, list[str]]:
    try:
        gateway = ProcurementGateway.configured(user.id)
        return gateway, gateway.allowed_centers(user.id) if gateway else []
    except (ValueError, OSError, ExternalSourceError) as exc:
        raise HTTPException(503, "Procurement configuration is unavailable") from exc


def _requests(server: OctopServer) -> ProcurementRequests:
    require_database(server)
    assert server.services is not None
    return ProcurementRequests(server.services.db)


def _authorized_request(
    server: OctopServer, user: User, request_id: str
) -> tuple[ProcurementRequests, ProcurementGateway, dict[str, Any]]:
    gateway, centers = _config(user)
    requests = _requests(server)
    row = requests.get(user.id, request_id)
    if row is None or gateway is None or row["cost_center"] not in centers:
        raise HTTPException(404, "Procurement request is unavailable")
    if row["destination"] != gateway.fingerprint:
        raise HTTPException(409, "The procurement gateway identity or endpoint changed")
    return requests, gateway, row


@router.get("")
def list_requests(
    user: User = Depends(current_user),
    server: OctopServer = Depends(get_server),
) -> dict[str, Any]:
    gateway, centers = _config(user)
    return {
        "enabled": gateway is not None and bool(centers),
        "cost_centers": centers,
        "requests": _requests(server).list(user.id, centers),
    }


@delegation_router.post("/delegation", summary="Manage the signed-in employee's ERP authorization")
async def delegation(
    form: DelegationRequest,
    user: User = Depends(current_user),
) -> ProcurementDelegation:
    gateway, centers = _config(user)
    if gateway is None or gateway.employee_id is None or not centers:
        if form.action == "STATUS":
            return ProcurementDelegation("DISABLED")
        raise HTTPException(404, "Employee ERP authorization is unavailable")
    try:
        return await gateway.delegation(form.action, form.state, form.code)
    except (GatewayUnavailable, OSError, ValueError) as exc:
        raise HTTPException(502, "The ERP authorization request could not be completed") from exc


router.include_router(delegation_router)


@router.post("/requests", status_code=201)
def create_draft(
    draft: ProcurementDraft,
    user: User = Depends(current_user),
    server: OctopServer = Depends(get_server),
) -> dict[str, str]:
    gateway, centers = _config(user)
    if gateway is None or draft.cost_center not in centers:
        raise HTTPException(403, "Cost center is not authorized")
    if not draft.reason.strip():
        raise HTTPException(422, "A purchase reason is required")
    request_id = _requests(server).create(
        user.id, draft.cost_center, gateway.fingerprint, draft.model_dump(exclude={"cost_center"})
    )
    return {"request_id": request_id}


@router.post("/requests/{request_id}/advance")
async def advance_request(
    request_id: UUID,
    user: User = Depends(current_user),
    server: OctopServer = Depends(get_server),
) -> dict[str, Any]:
    key = str(request_id)
    requests, gateway, row = _authorized_request(server, user, key)
    if row["state"] in TERMINAL:
        return public_request(row)
    try:
        state, approval, receipt = await gateway.run(json.loads(row["arguments_json"]))
    except DelegationRequired as exc:
        raise HTTPException(
            403, "The employee ERP delegation does not authorize this request"
        ) from exc
    except (GatewayUnavailable, OSError, ValueError) as exc:
        raise HTTPException(502, "Procurement gateway status is unavailable") from exc
    requests.observe(user.id, key, state, approval, receipt)
    updated = requests.get(user.id, key)
    assert updated is not None
    return public_request(updated)


@router.post(
    "/requests/{request_id}/refresh",
    summary="Refresh status without submitting a procurement write",
)
async def refresh_request(
    request_id: UUID,
    user: User = Depends(current_user),
    server: OctopServer = Depends(get_server),
) -> dict[str, Any]:
    key = str(request_id)
    requests, gateway, row = _authorized_request(server, user, key)
    if row["state"] not in REFRESHABLE:
        return public_request(row)
    try:
        observed = await gateway.status(key, row["cost_center"])
    except (GatewayUnavailable, OSError, ValueError) as exc:
        raise HTTPException(502, "Procurement gateway status is unavailable") from exc
    if observed is None:
        if row["state"] == "DRAFT":
            return public_request(row)
        raise HTTPException(404, "Procurement status is unavailable")
    if row["approval_id"] is not None and row["approval_id"] != observed.approval_id:
        raise HTTPException(409, "Procurement gateway returned a different approval")
    requests.observe(
        user.id,
        key,
        observed.state,
        observed.approval_id,
        observed.receipt,
        observed.reconciliation,
    )
    updated = requests.get(user.id, key)
    assert updated is not None
    return public_request(updated)
