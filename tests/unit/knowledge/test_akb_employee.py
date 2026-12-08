import dataclasses
import uuid

import pytest

from octop.infra.knowledge.akb_identity import OctopIdentity
from octop.infra.knowledge.external.adapters import akb_employee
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
