"""Employee-owned procurement requests and explicit advancement."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from octop.api.deps import current_user, get_server, require_database
from octop.infra.knowledge.external.types import ExternalSourceError
from octop.infra.procurement.gateway import GatewayUnavailable, ProcurementGateway
from octop.infra.procurement.repo import TERMINAL, ProcurementRequests, public_request
from octop.infra.server import OctopServer
from octop.infra.users.identity import User

router = APIRouter()


class ProcurementDraft(BaseModel):
    cost_center: str = Field(min_length=1, max_length=64)
    item_code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    quantity: int = Field(ge=1, le=10_000, strict=True)
    amount_minor: int = Field(ge=1, le=1_000_000_000, strict=True)
    reason: str = Field(min_length=1, max_length=256)


def _config(user: User) -> tuple[ProcurementGateway | None, list[str]]:
    try:
        gateway = ProcurementGateway.configured()
        return gateway, gateway.allowed_centers(user.id) if gateway else []
    except (ValueError, OSError, ExternalSourceError) as exc:
        raise HTTPException(503, "Procurement configuration is unavailable") from exc


def _requests(server: OctopServer) -> ProcurementRequests:
    require_database(server)
    assert server.services is not None
    return ProcurementRequests(server.services.db)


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
    gateway, centers = _config(user)
    requests = _requests(server)
    key = str(request_id)
    row = requests.get(user.id, key)
    if row is None or gateway is None or row["cost_center"] not in centers:
        raise HTTPException(404, "Procurement request is unavailable")
    if row["destination"] != gateway.fingerprint:
        raise HTTPException(409, "The procurement gateway identity or endpoint changed")
    if row["state"] in TERMINAL:
        return public_request(row)
    try:
        state, approval, receipt = await gateway.run(json.loads(row["arguments_json"]))
    except (GatewayUnavailable, OSError, ValueError) as exc:
        raise HTTPException(502, "Procurement gateway status is unavailable") from exc
    requests.observe(user.id, key, state, approval, receipt)
    updated = requests.get(user.id, key)
    assert updated is not None
    return public_request(updated)
