"""Human submission and immutable approval parameters at the Octop API."""

from types import SimpleNamespace

from tests.support.auth import auth_header


async def test_employee_procurement_keeps_submission_identity_and_request_id(env, monkeypatch):
    from octop.infra.procurement.gateway import ProcurementGateway

    client, server, admin = env
    employee = await server.user_manager.create(
        username="purchaser", password="TestPass12", role="user"
    )
    auth = await auth_header(client, username="purchaser")
    submissions = []
    decisions = [
        ("PENDING", "d0a31c9f-fd83-40c4-a527-f2762558b879", None),
        ("SUCCEEDED", None, {"requisition_id": "PR-001", "status": "created"}),
    ]

    async def run(arguments):
        submissions.append(dict(arguments))
        return decisions.pop(0)

    gateway = SimpleNamespace(
        fingerprint="gateway-a",
        allowed_centers=lambda user_id: ["CC-OPS"] if user_id == employee.id else [],
        run=run,
    )
    monkeypatch.setattr(ProcurementGateway, "configured", lambda: gateway)
    root = "/api/procurement"
    draft = {
        "cost_center": "CC-OPS",
        "item_code": "MONITOR-27",
        "quantity": 3,
        "amount_minor": 680000,
        "reason": "Replacement monitors",
    }
    assert (await client.post(root + "/requests", headers=admin, json=draft)).status_code == 403
    assert (
        await client.post(
            root + "/requests",
            headers=auth,
            json={**draft, "cost_center": "CC-PRIVATE"},
        )
    ).status_code == 403
    created = await client.post(root + "/requests", headers=auth, json=draft)
    assert created.status_code == 201, created.text
    identifier = created.json()["request_id"]
    advance = f"{root}/requests/{identifier}/advance"
    assert not submissions
    assert (await client.post(advance, headers=admin)).status_code == 404

    pending = await client.post(advance, headers=auth)
    assert pending.json()["state"] == "PENDING"
    gateway.fingerprint = "different-gateway"
    assert (await client.post(advance, headers=auth)).status_code == 409
    gateway.fingerprint = "gateway-a"
    receipt = await client.post(advance, headers=auth)
    assert receipt.json()["receipt"]["requisition_id"] == "PR-001"
    assert (await client.post(advance, headers=auth)).json() == receipt.json()
    assert submissions[0] == submissions[1]
    assert len(submissions) == 2
    assert submissions[0]["requested_by"] == str(employee.id)
    assert submissions[0]["request_key"] == identifier
