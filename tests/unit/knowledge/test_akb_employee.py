import dataclasses
import json
import uuid

import httpx
import pytest

from octop.infra.knowledge.akb_identity import OctopIdentity
from octop.infra.knowledge.external.adapters import akb_employee
from octop.infra.knowledge.external.http import _CLIENT
from octop.infra.knowledge.external.types import ExternalSourceError, ExternalSourceSpec


async def test_selects_from_current_employee_catalog_and_uses_fresh_assertions(monkeypatch):
    endpoint = "https://akb.example"
    monkeypatch.setenv("OCTOP_AKB_EMPLOYEE_ENDPOINT", endpoint)
    monkeypatch.setenv("OCTOP_AKB_IDENTITY_ENABLED", "true")
    calls = []
    monkeypatch.setattr(akb_employee, "issue_assertion", lambda identity: uuid.uuid4().hex)

    async def get(*args, **kwargs):
        calls.append(("catalog", kwargs["headers"]["X-Octop-Identity"]))
        return {
            "data": [
                {"knowledgeBaseId": "KB_A", "name": "办公设备", "description": "显示器采购"},
                {"knowledgeBaseId": "KB_B", "name": "采购制度", "description": "报销明细"},
            ]
        }

    async def post(url, *, headers, payload, **kwargs):
        assert url.endswith("/employee/retrievals")
        assert headers["Content-Type"] == "application/json"
        assert headers["X-Knowledge-Base-Id"] == payload["knowledgeBaseId"]
        calls.append((payload["knowledgeBaseId"], headers["X-Octop-Identity"]))
        return {
            "data": {"chunks": [{"id": payload["knowledgeBaseId"], "content": "test", "score": 1}]}
        }

    monkeypatch.setattr(akb_employee, "get_json", get)
    monkeypatch.setattr(akb_employee, "post_json", post)
    spec = ExternalSourceSpec(
        binding_id="employee-kb",
        display_name="Employee directory",
        kind="akb-employee",
        endpoint=endpoint,
        octop_identity=OctopIdentity("42", "procurement"),
    )
    result = await akb_employee.search(spec, {"api_key": "fixture"}, "显示器采购", top_k=1)
    assert result.chunks[0].ref == "KB_A"
    assert [name for name, _ in calls] == ["catalog", "KB_A", "KB_B"]
    assert len({assertion for _, assertion in calls}) == 3

    calls.clear()
    fixed = dataclasses.replace(spec, ref="KB_B")
    assert (await akb_employee.search(fixed, {"api_key": "fixture"}, "采购", top_k=1)).chunks[
        0
    ].ref == "KB_B"
    assert [name for name, _ in calls] == ["KB_B"]

    with pytest.raises(ExternalSourceError, match="employee identity"):
        await akb_employee.search(
            dataclasses.replace(spec, octop_identity=None), {"api_key": "fixture"}, "采购", top_k=1
        )
    with pytest.raises(ExternalSourceError, match="not approved"):
        await akb_employee.search(
            dataclasses.replace(spec, endpoint="https://other.example"),
            {"api_key": "fixture"},
            "采购",
            top_k=1,
        )


@pytest.mark.parametrize("blocked_status", [401, 403, 429, 503])
async def test_employee_retrieval_isolates_library_failures_and_retries_with_new_identity(
    monkeypatch, blocked_status
):
    endpoint = "https://akb.example"
    monkeypatch.setenv("OCTOP_AKB_EMPLOYEE_ENDPOINT", endpoint)
    monkeypatch.setenv("OCTOP_AKB_IDENTITY_ENABLED", "true")
    monkeypatch.setattr(akb_employee, "issue_assertion", lambda _: uuid.uuid4().hex)
    assertions = set()
    attempts = {"catalog": 0, "KB_A": 0, "KB_B": 0}

    def upstream(request):
        assertion = request.headers["X-Octop-Identity"]
        assert assertion not in assertions
        assertions.add(assertion)
        if request.method == "GET":
            attempts["catalog"] += 1
            if attempts["catalog"] == 1:
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"knowledgeBaseId": "KB_A", "name": "采购"},
                        {"knowledgeBaseId": "KB_B", "name": "制度"},
                    ]
                },
            )
        ref = json.loads(request.content)["knowledgeBaseId"]
        attempts[ref] += 1
        if ref == "KB_B":
            return httpx.Response(blocked_status)
        if attempts["KB_A"] == 1:
            return httpx.Response(502)
        return httpx.Response(200, json={"data": {"chunks": [{"content": "允许访问", "score": 1}]}})

    spec = ExternalSourceSpec(
        "employee",
        "Employee directory",
        "akb-employee",
        endpoint,
        octop_identity=OctopIdentity("42", "procurement"),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        token = _CLIENT.set(client)
        try:
            call = akb_employee.search(spec, {"api_key": "fixture"}, "采购", top_k=2)
            if blocked_status == 401:
                with pytest.raises(ExternalSourceError) as revoked:
                    await call
                assert revoked.value.code == "INVALID_CREDENTIALS"
            else:
                result = await call
                assert [chunk.ref for chunk in result.chunks] == ["KB_A"]
                (warning,) = result.warnings
                assert warning.source_id == "employee"
                assert (
                    warning.code
                    == {403: "FORBIDDEN", 429: "RATE_LIMITED", 503: "UPSTREAM_ERROR"}[
                        blocked_status
                    ]
                )
                assert "KB_B" not in warning.message
        finally:
            _CLIENT.reset(token)
    assert attempts == {"catalog": 2, "KB_A": 2, "KB_B": 2 if blocked_status == 503 else 1}
