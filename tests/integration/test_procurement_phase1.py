"""Human submission and immutable approval parameters at the Octop API."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from octop.infra.procurement.gateway import (
    GatewayUnavailable,
    ProcurementGateway,
    ProcurementObservation,
)
from tests.support.auth import auth_header


async def test_employee_procurement_keeps_submission_identity_and_request_id(env, monkeypatch):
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
    monkeypatch.setattr(ProcurementGateway, "configured", lambda _: gateway)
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


@pytest.mark.parametrize("outcome", ["APPLIED", "NOT_APPLIED"])
async def test_employee_can_refresh_reconciliation_without_reexecuting(env, monkeypatch, outcome):
    client, server, admin = env
    employee = await server.user_manager.create(
        username="purchaser", password="TestPass12", role="user"
    )
    auth = await auth_header(client, username="purchaser")
    writes = []
    reads = []
    cost_centers = ["CC-OPS"]
    approval_id = "d0a31c9f-fd83-40c4-a527-f2762558b879"
    observed = None

    async def run(arguments):
        writes.append(arguments)
        return "UNKNOWN", approval_id, None

    async def status(key, asset):
        reads.append((key, asset))
        return observed

    gateway = SimpleNamespace(
        fingerprint="gateway-a",
        allowed_centers=lambda user_id: cost_centers if user_id == employee.id else [],
        run=run,
        status=status,
    )
    monkeypatch.setattr(ProcurementGateway, "configured", lambda _: gateway)
    root = "/api/procurement"
    created = await client.post(
        root + "/requests",
        headers=auth,
        json={
            "cost_center": "CC-OPS",
            "item_code": "MONITOR-27",
            "quantity": 3,
            "amount_minor": 680000,
            "reason": "Replacement monitors",
        },
    )
    assert created.status_code == 201, created.text
    key = created.json()["request_id"]
    refresh = f"{root}/requests/{key}/refresh"
    advance = f"{root}/requests/{key}/advance"
    assert (await client.post(refresh, headers=auth)).json()["state"] == "DRAFT"
    assert not writes
    assert (await client.post(advance, headers=auth)).json()["state"] == "UNKNOWN"
    assert len(writes) == 1

    assert (await client.post(refresh, headers=admin)).status_code == 404
    cost_centers.clear()
    assert (await client.post(refresh, headers=auth)).status_code == 404
    cost_centers.append("CC-OPS")
    observed = ProcurementObservation("PENDING", approval_id, None, None)
    assert (await client.post(refresh, headers=auth)).json()["state"] == "UNKNOWN"
    observed = ProcurementObservation(
        "RECONCILED", "dddddddd-dddd-4ddd-8ddd-dddddddddddd", None, outcome
    )
    assert (await client.post(refresh, headers=auth)).status_code == 409

    observed = ProcurementObservation("RECONCILED", approval_id, None, outcome)
    refreshed = await client.post(refresh, headers=auth)
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["state"] == "RECONCILED"
    assert refreshed.json()["reconciliation"] == outcome
    assert refreshed.json()["receipt"] is None
    assert (await client.post(refresh, headers=auth)).json() == refreshed.json()
    assert (await client.post(advance, headers=auth)).json() == refreshed.json()
    assert (await client.get(root, headers=auth)).json()["requests"] == [refreshed.json()]
    assert len(writes) == 1
    assert reads == [(key, "CC-OPS")] * 4


async def test_gateway_status_is_bound_to_the_request_uri_tool_and_asset(monkeypatch):
    key = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    approval = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    uri = "emp://write-requests/status?key=" + key
    observed = {
        "id": approval,
        "tool": "create_purchase_requisition",
        "asset": "CC-OPS",
        "state": "RECONCILED",
        "reconciliation": "APPLIED",
    }

    async def rpc(_gateway, method, name, params):
        assert (method, name, params) == ("resources/read", uri, {"uri": uri})
        return {
            "result": {
                "contents": [
                    {"uri": uri, "mimeType": "application/json", "text": json.dumps(observed)}
                ]
            }
        }

    monkeypatch.setattr(ProcurementGateway, "_rpc", rpc)
    gateway = ProcurementGateway(
        "https://mcp.example/modern",
        "https://identity.example/identity",
        "workload",
        "key",
        "access",
        None,
    )
    assert await gateway.status(key, "CC-OPS") == ProcurementObservation(
        "RECONCILED", approval, None, "APPLIED"
    )
    for field, invalid in (
        ("asset", "CC-HR"),
        ("tool", "update_employee"),
        ("reconciliation", "UNVERIFIED"),
    ):
        original = observed[field]
        observed[field] = invalid
        with pytest.raises(GatewayUnavailable):
            await gateway.status(key, "CC-OPS")
        observed[field] = original


def test_procurement_uses_only_the_active_employees_unique_enrollment(monkeypatch, tmp_path):
    path = tmp_path / "employees.json"
    first = "octop-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    second = "octop-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    alice_key = str(tmp_path / "alice.pem")
    bob_key = str(tmp_path / "bob.pem")
    employees = {
        "1": {"client_id": first, "key_file": alice_key},
        "2": {"client_id": second, "key_file": bob_key},
    }
    path.write_text(json.dumps(employees))
    monkeypatch.setenv("OCTOP_PROCUREMENT_EMPLOYEE_FILE", str(path))
    monkeypatch.setenv("OCTOP_PROCUREMENT_MCP_ENDPOINT", "https://mcp.example/modern")
    monkeypatch.setenv("OCTOP_WORKLOAD_ISSUER", "https://identity.example/identity")
    monkeypatch.setenv("OCTOP_PROCUREMENT_ACCESS_FILE", str(tmp_path / "cost-centers.json"))
    monkeypatch.setenv("OCTOP_PROCUREMENT_CLIENT_ID", "octop-cccccccc-cccc-4ccc-8ccc-cccccccccccc")
    monkeypatch.setenv("OCTOP_PROCUREMENT_CLIENT_KEY_FILE", str(tmp_path / "shared.pem"))

    alice = ProcurementGateway.configured(1)
    bob = ProcurementGateway.configured(2)
    assert alice and bob
    assert (alice.client_id, alice.signing_key_file) == (first, alice_key)
    assert (bob.client_id, bob.signing_key_file) == (second, bob_key)
    assert alice.fingerprint != bob.fingerprint
    assert ProcurementGateway.configured(3) is None

    employees["2"]["client_id"] = first
    path.write_text(json.dumps(employees))
    with pytest.raises(ValueError, match="shared employee"):
        ProcurementGateway.configured(2)
    path.write_text('{"1": {}, "1": {}}')
    with pytest.raises(ValueError, match="Duplicate employee"):
        ProcurementGateway.configured(1)


async def test_erp_delegation_uses_the_employee_workload_and_https_consent(monkeypatch):
    from octop.infra.procurement import gateway as module

    consent_url = "https://erp.example/authorize?state=temporary"
    response = {"state": "AWAITING_ERP", "authorizationUrl": consent_url, "account": "EMPLOYEE1"}

    @asynccontextmanager
    async def authorized(gateway):
        assert gateway.employee_id == 42
        yield None, "employee-token"

    async def post(_, url, **options):
        assert url == "https://mcp.example/modern/employee-delegation"
        assert options["headers"]["Authorization"] == "Bearer employee-token"
        assert options["json"] == {
            "tool": "create_purchase_requisition",
            "action": "START",
            "state": None,
            "code": None,
        }
        return response

    monkeypatch.setattr(ProcurementGateway, "_authorized", authorized)
    monkeypatch.setattr(module, "_post", post)
    common = (
        "https://mcp.example/modern",
        "https://identity.example/identity",
        "client",
        "key",
        "access",
        None,
    )
    disabled = await ProcurementGateway(*common).delegation("STATUS", None, None)
    assert disabled.state == "DISABLED"
    employee = ProcurementGateway(*common, employee_id=42)
    consent = await employee.delegation("START", None, None)
    assert consent.authorization_url == consent_url and consent.account == "EMPLOYEE1"
    response["authorizationUrl"] = "https://user@erp.example/authorize"
    with pytest.raises(GatewayUnavailable):
        await employee.delegation("START", None, None)


async def test_invalid_delegation_requests_do_not_echo_oauth_codes(env):
    client, _, admin = env
    response = await client.post(
        "/api/procurement/delegation",
        headers=admin,
        json={"action": "COMPLETE", "state": "state", "code": "private-oauth-code-" + "x" * 4096},
    )
    assert response.status_code == 422
    assert "private-oauth-code-" not in response.text
