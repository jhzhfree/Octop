"""Jira calls use the registered expert and the current chat identity."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from octop.infra.enterprise_assistant import jira

if TYPE_CHECKING:
    from octop.infra.db.services import RepoBundle

CLIENT = "octop-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
MCP = "https://mcp.example/mcp/acme/jira/modern"
ISSUER = "https://octop.example/identity"


async def test_jira_tool_uses_bound_identity_and_filters_result(tmp_path, monkeypatch):
    monkeypatch.setenv("OCTOP_JIRA_MCP_ENDPOINT", MCP)
    monkeypatch.setenv("OCTOP_WORKLOAD_ISSUER", ISSUER)
    enrollment = tmp_path / "jira.json"
    key = tmp_path / "expert.pem"
    enrollment.write_text(json.dumps({"expert": {"client_id": CLIENT, "key_file": str(key)}}))
    monkeypatch.setenv("OCTOP_JIRA_ENROLLMENTS_FILE", str(enrollment))
    repos = cast(
        "RepoBundle",
        SimpleNamespace(
            agent_repo=SimpleNamespace(get=lambda _: SimpleNamespace(user_id=19, enabled=True)),
            user_repo=SimpleNamespace(get=lambda _: SimpleNamespace(disabled=False)),
            settings_repo=SimpleNamespace(get=lambda _: None),
        ),
    )
    assert jira.build_jira_tool(repos, "other") is None
    tool = jira.build_jira_tool(repos, "expert")
    assert tool is not None
    args = {"asset_id": "PLAT", "issue_key": "PLAT-42"}
    calls = []
    issued = {
        "asset_id": "PLAT",
        "issue_key": "PLAT-42",
        "summary": "Prepare release",
        "status": "Open",
        "issue_type": "Task",
    }

    @asynccontextmanager
    async def authorized(
        issuer, client_id, key_file, ca_file, user, *, agent_id, resource, private_key=None
    ):
        assert (issuer, client_id, key_file, ca_file, user, agent_id, resource) == (
            ISSUER,
            CLIENT,
            str(key),
            None,
            19,
            "expert",
            MCP,
        )
        calls.append(client_id)
        yield object(), "fixture-token"

    async def rpc(_, endpoint, access, method, name, params, *, post):
        assert (endpoint, access, method, name, params) == (
            MCP,
            "fixture-token",
            "tools/call",
            "get_jira_issue",
            {"name": "get_jira_issue", "arguments": args},
        )
        return {"result": {"isError": False, "structuredContent": {**issued, "hidden": "private"}}}

    monkeypatch.setattr(jira, "authorized_workload", authorized)
    monkeypatch.setattr(jira, "modern_rpc", rpc)
    for user, agent in (("20", "expert"), ("19", "other"), (None, "expert")):
        result = await tool.ainvoke(
            args, config={"configurable": {"user": user, "agent_id": agent}}
        )
        assert result == {"error": "JIRA_ACCESS_DENIED"}
    config = {"configurable": {"user": "19", "agent_id": "expert"}}
    assert await tool.ainvoke({**args, "issue_key": "FIN-7"}, config=config) == {
        "error": "JIRA_ISSUE_UNAVAILABLE"
    }
    assert not calls
    assert await tool.ainvoke(args, config=config) == issued
    issued["asset_id"] = "FIN"
    assert await tool.ainvoke(args, config=config) == {"error": "JIRA_GATEWAY_UNAVAILABLE"}
    enrollment.write_text("{}")
    assert await tool.ainvoke(args, config=config) == {"error": "JIRA_ACCESS_DENIED"}
    assert calls == [CLIENT, CLIENT]
