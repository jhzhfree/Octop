"""Operator bindings, receipt recovery and AKB projections."""

import importlib.util
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest


@pytest.fixture
def ops(monkeypatch):
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "governed-operations" / "main.py"
    spec = importlib.util.spec_from_file_location("governed_operations", plugin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("OPS_AGENT", "it")
    monkeypatch.setenv("OPS_USER", "7")
    cfg = {"user": 7, "agent_id": "it", "thread_id": "thread"}
    monkeypatch.setattr(module, "get_config", lambda: {"configurable": cfg})
    return module, cfg


@pytest.mark.asyncio
async def test_thread_recovery(ops, monkeypatch):
    module, cfg = ops
    key = module._execution()
    invoke = AsyncMock(
        side_effect=[
            {"decision": "APPROVAL", "approval_id": "approved"},
            TimeoutError(),
            {
                "decision": "RECEIPT",
                "execution_id": key,
                "business_status": "SUCCESS",
                "invocation_id": "id",
                "secret": "ignore",
            },
        ]
    )
    monkeypatch.setattr(module, "_invoke", invoke)
    assert json.loads(await module.maintenance_ticket("request"))["approval_id"] == "approved"
    assert "UNKNOWN" in await module.maintenance_ticket("resume", "approved")
    result = json.loads(await module.maintenance_ticket())
    assert result["business_status"] == "SUCCESS" and "secret" not in result
    calls = [c.args[0] for c in invoke.await_args_list]
    assert all(call["execution_id"] == key for call in calls)
    assert calls[-1] == {"tool_id": "ticket", "execution_id": key, "operation": "status"}
    cfg["thread_id"] = "second"
    assert module._execution() != key
    assert await module.maintenance_ticket("resume") == "INVALID_ACTION"
    cfg["user"] = 8
    assert await module.maintenance_ticket("request") == "DENIED"
    assert invoke.await_count == 3


@pytest.mark.asyncio
async def test_catalog_scope(ops, monkeypatch):
    module, cfg = ops
    for name, value in {
        "OPS_AKB": "https://knowledge.invalid",
        "OPS_KB": "5",
        "OPS_AKB_TOKEN": "session",
    }.items():
        monkeypatch.setenv(name, value)

    def handler(request):
        assert request.url == "https://knowledge.invalid/api/knowledge/agent/sources"
        assert request.headers["Authorization"] == "Bearer session"
        assert json.loads(request.content) == {"knowledgeBaseId": 5, "keyword": "desk"}
        return httpx.Response(
            200, json={"success": True, "data": [{"code": "a", "title": "desk", "path": "private"}]}
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs),
    )
    assert json.loads(await module.akb_sources("desk")) == [{"code": "a", "title": "desk"}]
    cfg["agent_id"] = "other"
    assert await module.akb_sources("desk") == "UNAVAILABLE"


@pytest.mark.asyncio
async def test_passage_reauthorization_and_minimal_projection(ops, monkeypatch):
    module, cfg = ops
    passage = {
        "source": "manual",
        "unit": "sec-1",
        "revision": 2,
        "text": "desk",
        "internal": "discard",
    }
    invoke = AsyncMock(
        side_effect=[
            {"decision": "ALLOW", "output": json.dumps([passage])},
            {"decision": "BLOCK", "output": "private"},
            {"decision": "ALLOW", "output": json.dumps([passage] * 4)},
            TimeoutError(),
        ]
    )
    monkeypatch.setattr(module, "_invoke", invoke)
    body = json.loads(await module.akb_passages("desk"))
    assert body["untrusted_passages"] == [
        {"source": "manual", "unit": "sec-1", "revision": 2, "text": "desk"}
    ]
    assert await module.akb_passages("desk") == "BLOCK"
    assert await module.akb_passages("desk") == "UNAVAILABLE"
    assert await module.akb_passages("desk") == "UNAVAILABLE"
    assert await module.akb_passages(" " * 8) == "INVALID_KEYWORD"
    cfg["user"] = 8
    assert await module.akb_passages("desk") == "UNAVAILABLE"
    calls = [entry.args[0] for entry in invoke.await_args_list]
    assert len(calls) == len({call["execution_id"] for call in calls}) == 4
    assert all(set(call) == {"text", "tool_id", "execution_id"} for call in calls)


@pytest.mark.asyncio
async def test_business_mode_and_scope(ops, monkeypatch):
    module, cfg = ops
    monkeypatch.setenv("OPS_BUSINESS_ROUTES", '{"orders":"on_behalf_of"}')
    invoke = AsyncMock(return_value={"decision": "ALLOW", "output": "ready"})
    monkeypatch.setattr(module, "_invoke", invoke)
    prepare = json.loads(await module.business_operation("orders", {}))
    assert prepare["execution_mode"] == "on_behalf_of"
    assert await module.business_operation("unregistered", {}, "run") == "DENIED"
    invoke.assert_not_awaited()
    result = await module.business_operation("orders", {"state": "new"}, "run")
    assert json.loads(result) == {"untrusted_output": "ready"}
    assert invoke.await_args.args[0] == {**prepare, "arguments": {"state": "new"}}
    cfg["user"] = 8
    assert await module.business_operation("orders", {}, "run") == "DENIED"
    assert invoke.await_count == 1
