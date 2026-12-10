"""Jira calls use the registered expert and the current chat identity."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool as model_tool
from pydantic import Field

from octop.infra.agents.middleware.jira_discovery import (
    JiraToolDiscoveryMiddleware,
    jira_discovery_scope,
)
from octop.infra.enterprise_assistant import jira

if TYPE_CHECKING:
    from octop.infra.db.services import RepoBundle

CLIENT = "octop-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
MCP = "https://mcp.example/mcp/acme/jira/modern"
ISSUER = "https://octop.example/identity"


class _DiscoveryModel(FakeMessagesListChatModel):
    offered: list[set[str]] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.offered.append({tool.name for tool in tools})
        return self


async def test_chat_rediscovers_per_turn_and_blocks_a_hidden_jira_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("OCTOP_JIRA_MCP_ENDPOINT", MCP)
    enrollment = tmp_path / "jira.json"
    enrollment.write_text(
        json.dumps({"expert": {"client_id": CLIENT, "key_file": str(enrollment)}})
    )
    monkeypatch.setenv("OCTOP_JIRA_ENROLLMENTS_FILE", str(enrollment))
    repos = cast(
        "RepoBundle",
        SimpleNamespace(
            agent_repo=SimpleNamespace(get=lambda _: SimpleNamespace(user_id=19, enabled=True)),
            user_repo=SimpleNamespace(get=lambda _: SimpleNamespace(disabled=False)),
            settings_repo=SimpleNamespace(get=lambda _: None),
        ),
    )

    @model_tool
    def unrelated() -> str:
        """Keep a non-Jira tool available when the Jira gateway is unavailable."""
        return "ok"

    calls = []
    names = ["get_jira_issue"]
    hide_list = True
    project_metadata = {}

    async def rpc(_, agent_id, employee_id, method, name, params, *, expected_client_id):
        assert (agent_id, employee_id, method, name, expected_client_id) == (
            "expert",
            19,
            "tools/list",
            None,
            CLIENT,
        )
        calls.append(params.get("cursor"))
        if "cursor" not in params and hide_list:
            return {
                "result": {
                    "tools": [
                        {
                            "name": "list_jira_issues",
                            "annotations": {"readOnlyHint": True},
                            "_meta": {"io.enterprisemcp/invocationGranted": False},
                        }
                    ],
                    "nextCursor": "next",
                }
            }, None
        return {
            "result": {
                "tools": [
                    {
                        "name": tool_name,
                        "annotations": {"readOnlyHint": True},
                        **(
                            {"_meta": project_metadata[tool_name]}
                            if tool_name in project_metadata
                            else {}
                        ),
                    }
                    for tool_name in names
                ]
            }
        }, None

    monkeypatch.setattr(jira, "jira_rpc", rpc)
    model = _DiscoveryModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "list_jira_issues",
                        "args": {"asset_id": "PLAT"},
                        "id": "hidden",
                    }
                ],
            ),
            AIMessage(content="Done"),
        ]
    )
    chat = create_agent(
        model,
        [*jira.build_jira_tools(repos, "expert"), unrelated],
        middleware=[JiraToolDiscoveryMiddleware(repos, "expert")],
    )
    config = {"configurable": {"user": "19", "agent_id": "expert"}}
    with jira_discovery_scope():
        result = await chat.ainvoke({"messages": [{"role": "user", "content": "Jira"}]}, config)
    (denied,) = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert json.loads(denied.content) == {"error": "JIRA_ACCESS_DENIED"}
    assert model.offered == [{"get_jira_issue", "unrelated"}] * 2
    assert calls == [None, "next"]

    model.responses = [AIMessage(content="Done")]
    model.i = 0
    hide_list = False
    names[:] = ["list_jira_issues"]
    with jira_discovery_scope():
        await chat.ainvoke({"messages": [{"role": "user", "content": "Jira"}]}, config)
    assert model.offered[-1] == {"list_jira_issues", "unrelated"}
    assert calls == [None, "next", None]

    with jira_discovery_scope():
        await chat.ainvoke(
            {"messages": [{"role": "user", "content": "Jira"}]},
            {"configurable": {"user": "20", "agent_id": "expert"}},
        )
    assert model.offered[-1] == {"unrelated"}
    assert calls == [None, "next", None]

    report = await jira.probe_jira(repos, "expert", 19, CLIENT, include_tools=True)
    assert report.status == "ready"
    assert report.tools == jira.JiraToolPermissions("not_discovered", "legacy_discovery")

    names.clear()
    report = await jira.probe_jira(repos, "expert", 19, CLIENT, include_tools=True)
    assert report.status == "missing_tool"
    assert report.tools == jira.JiraToolPermissions("not_discovered", "not_discovered")

    names[:] = ["get_jira_issue", "list_jira_issues"]
    project_metadata.update(
        get_jira_issue={
            "io.enterprisemcp/invocationGranted": True,
            "io.enterprisemcp/jiraProjectGrants": ["PLAT"],
        },
        list_jira_issues={
            "io.enterprisemcp/invocationGranted": True,
            "io.enterprisemcp/jiraProjectGrants": ["VOID", "PLAT"],
        },
    )
    model.responses = [
        AIMessage(
            content="", tool_calls=[{"name": "list_jira_projects", "args": {}, "id": "projects"}]
        ),
        AIMessage(content="Done"),
    ]
    model.i = 0
    with jira_discovery_scope():
        result = await chat.ainvoke(
            {"messages": [{"role": "user", "content": "List Jira projects"}]}, config
        )
    (directory,) = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert "list_jira_projects" in model.offered[-1]
    assert json.loads(directory.content) == {
        "projects": [
            {"project_key": "PLAT", "issue_lookup": True, "project_listing": True},
            {"project_key": "VOID", "issue_lookup": False, "project_listing": True},
        ]
    }

    project_metadata["get_jira_issue"]["io.enterprisemcp/jiraProjectGrants"] = ["invalid key"]
    assert await jira.discover_jira_read_tools(repos, "expert", 19, CLIENT) == {
        "get_jira_issue",
        "list_jira_issues",
    }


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
