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
    assert not jira.build_jira_tools(repos, "other")
    tools = {tool.name: tool for tool in jira.build_jira_tools(repos, "expert")}
    tool = tools["get_jira_issue"]
    list_issues = tools["list_jira_issues"]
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
        if name == "list_jira_issues":
            assert (endpoint, access, method, params) == (
                MCP,
                "fixture-token",
                "tools/call",
                {"name": "list_jira_issues", "arguments": {"asset_id": "PLAT"}},
            )
            return {
                "result": {
                    "isError": False,
                    "structuredContent": {
                        "asset_id": "PLAT",
                        "issues": [{**issued, "hidden": "private"}],
                        "has_more": True,
                    },
                }
            }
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
        assert await list_issues.ainvoke(
            {"asset_id": "PLAT"}, config={"configurable": {"user": user, "agent_id": agent}}
        ) == {"error": "JIRA_ACCESS_DENIED"}
    config = {"configurable": {"user": "19", "agent_id": "expert"}}
    assert await tool.ainvoke({**args, "issue_key": "FIN-7"}, config=config) == {
        "error": "JIRA_ISSUE_UNAVAILABLE"
    }
    assert not calls
    assert await tool.ainvoke(args, config=config) == issued
    assert await list_issues.ainvoke({"asset_id": "PLAT"}, config=config) == {
        "asset_id": "PLAT",
        "issues": [{key: value for key, value in issued.items() if key != "asset_id"}],
        "has_more": True,
    }
    issued["asset_id"] = "FIN"
    assert await tool.ainvoke(args, config=config) == {"error": "JIRA_GATEWAY_UNAVAILABLE"}
    issued["issue_key"] = "FIN-7"
    assert await list_issues.ainvoke({"asset_id": "PLAT"}, config=config) == {
        "error": "JIRA_GATEWAY_UNAVAILABLE"
    }
    enrollment.write_text("{}")
    assert await tool.ainvoke(args, config=config) == {"error": "JIRA_ACCESS_DENIED"}
    assert calls == [CLIENT] * 4
