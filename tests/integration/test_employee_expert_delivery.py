import asyncio
import socket

import pytest
import uvicorn
from langgraph.config import var_child_runnable_config
from mcp.server.fastmcp import Context, FastMCP

from octop.infra.knowledge.external.adapters import akb_employee
from octop.infra.knowledge.tools import build_knowledge_tools
from tests.support.auth import ensure_users, seed_openai_provider
from tests.support.http import chat_ws_path, ws_connect


@pytest.fixture
async def demo_mcp():
    app = FastMCP("Business fixtures", stateless_http=True, json_response=True)

    def check(ctx: Context):
        assert ctx.request_context.request.headers["authorization"] == "Bearer simulated-employee"

    @app.tool()
    def oa_inbox(ctx: Context) -> str:
        check(ctx)
        return "OA-TEST-1"

    @app.tool()
    def jira_issue(ctx: Context) -> str:
        check(ctx)
        return "JIRA-TEST-2"

    @app.tool()
    def git_status(ctx: Context) -> str:
        check(ctx)
        return "GIT-TEST-3"

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app.streamable_http_app(), log_level="error"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.02)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


async def test_personal_expert_delivers_employee_knowledge_tools_memory_and_history(
    env, monkeypatch, demo_mcp
):
    client, server, admin = env
    await seed_openai_provider(client, admin)
    auth = await ensure_users(client, admin, "buyer-a", "buyer-b")
    owner, colleague = auth["buyer-a"], auth["buyer-b"]
    owner_id = (await client.get("/api/auth/me", headers=owner)).json()["id"]
    colleague_id = (await client.get("/api/auth/me", headers=colleague)).json()["id"]
    endpoint = "https://akb.example"
    monkeypatch.setenv("OCTOP_AKB_EMPLOYEE_ENDPOINT", endpoint)
    monkeypatch.setenv("OCTOP_AKB_IDENTITY_ENABLED", "true")

    async def source(ref=""):
        response = await client.post(
            "/api/external-knowledge/sources",
            headers=admin,
            json={
                "display_name": f"Staff AKB {ref}",
                "kind": "akb-employee",
                "endpoint": endpoint,
                "api_key": "fixture",
                "shared": True,
                "ref": ref,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["source_id"]

    directory = await source()
    monkeypatch.setenv("OCTOP_AKB_DEFAULT_EMPLOYEE_SOURCE_ID", directory)

    names = ["oa-fixture", "jira-fixture", "git-fixture"]
    configured = await client.put(
        "/api/connectors/custom-mcp",
        headers=owner,
        json={
            "servers": {
                name: {
                    "transport": "streamable_http",
                    "url": demo_mcp,
                    "headers": {"Authorization": "Bearer simulated-employee"},
                }
                for name in names
            }
        },
    )
    assert configured.status_code == 200, configured.text
    package = await client.post(
        "/api/skill-packages", headers=admin, json={"name": "Procurement skills"}
    )
    package.raise_for_status()
    package_id = package.json()["id"]
    skill = "purchase-policy"
    skill_response = await client.post(
        f"/api/skill-packages/{package_id}/skills",
        headers=admin,
        json={
            "name": skill,
            "content": "---\nname: purchase-policy\ndescription: Procurement rules\n---\nUse the employee knowledge library.",
        },
    )
    assert skill_response.status_code == 200, skill_response.text
    draft = {
        "name": "personal-procurement",
        "providers": ["openai"],
        "default_model": "openai:gpt-4o",
        "skill_package_ids": [package_id],
        "mcp_servers": names,
    }
    wrong_owner = await client.post(
        "/api/agents/from-expert/default", headers=colleague, json=draft
    )
    assert wrong_owner.json()["error"]["code"] == "CONNECTOR_NOT_BOUND"
    created = await client.post("/api/agents/from-expert/default", headers=owner, json=draft)
    assert created.status_code == 201, created.text
    expert = created.json()["agent_id"]
    assert created.json()["user_id"] == owner_id
    other = await client.post(
        "/api/agents/from-expert/default", headers=colleague, json={"name": "own-expert"}
    )
    other.raise_for_status()
    other_expert = other.json()["agent_id"]
    root = f"/api/agents/{expert}"
    mount = await client.get(root + "/skill-packages", headers=owner)
    assert mount.json()["package_ids"] == [package_id]

    registry = server.app_runtime.agent_registry
    gateway = server.app_runtime.gateway
    loads = []
    real_load = registry._get_or_load_mcp_tools

    async def load(uid, name, _spec):
        loads.append((uid, name))
        return await real_load(uid, name, _spec)

    monkeypatch.setattr(registry, "_get_or_load_mcp_tools", load)
    async with ws_connect(client._octop_app, chat_ws_path(expert, owner)) as ws:
        await ws.send_json(
            {"type": "user_turn", "text": "查采购制度", "mcp_servers": names, "skills": [skill]}
        )
        frames = await ws.drain_turn()
    assert frames[-1]["type"] == "done", frames
    assert set(loads) == {(owner_id, name) for name in names}
    assert registry.get_agent(expert).last_request["skills"] == [skill]
    loaded_tools = {tool.name: tool for tool in registry.get_agent(expert)._mcp_tools}
    for name, expected in (
        ("oa-fixture_oa_inbox", "OA-TEST-1"),
        ("jira-fixture_jira_issue", "JIRA-TEST-2"),
        ("git-fixture_git_status", "GIT-TEST-3"),
    ):
        assert expected in str(await loaded_tools[name].ainvoke({}))
    assert (
        registry.get_agent(expert).last_request["configurable"]["external_knowledge_catalog"][0][
            "id"
        ]
        == directory
    )

    monkeypatch.setattr(
        akb_employee, "issue_assertion", lambda identity: f"employee:{identity.user_id}"
    )

    async def catalog(_url, *, headers, **_):
        return {
            "data": [
                {
                    "knowledgeBaseId": f"KB_{headers['X-Octop-Identity'].split(':')[-1]}",
                    "name": "采购",
                }
            ]
        }

    async def retrieve(_url, *, headers, payload, **_):
        subject = headers["X-Octop-Identity"].split(":")[-1]
        assert payload["knowledgeBaseId"] == f"KB_{subject}"
        return {"data": {"chunks": [{"content": f"policy-for-employee-{subject}", "score": 1}]}}

    monkeypatch.setattr(akb_employee, "get_json", catalog)
    monkeypatch.setattr(akb_employee, "post_json", retrieve)
    (tool,) = build_knowledge_tools(server.services)

    def turn_config(agent_id, user_id, source="dashboard"):
        request = {"agent_id": agent_id, "source": source, "configurable": {"user": str(user_id)}}
        gateway.processor._attach_turn_knowledge_config(
            request,
            user_id=user_id,
            is_admin=False,
            explicit_ids=None,
            locale="zh",
            agent_id=agent_id,
        )
        return request

    for agent_id, user_id in ((expert, owner_id), (other_expert, colleague_id)):
        token = var_child_runnable_config.set(turn_config(agent_id, user_id))
        try:
            result = await tool.ainvoke({"query": "采购制度"})
            assert f"policy-for-employee-{user_id}" in result, result
            assert (
                f"policy-for-employee-{colleague_id if user_id == owner_id else owner_id}"
                not in result
            )
        finally:
            var_child_runnable_config.reset(token)

    assert turn_config(expert, owner_id, "cron")["configurable"]["external_knowledge_catalog"] == []
    fixed = await source(f"KB_{owner_id}")
    repo = server.services.external_knowledge_repo
    repo.set_binding(source_id=fixed, target_type="agent", target_id=expert)
    assert [
        item["id"]
        for item in turn_config(expert, owner_id)["configurable"]["external_knowledge_catalog"]
    ] == [fixed]
    repo.set_binding(source_id=fixed, target_type="agent", target_id=expert, enabled=False)
    assert turn_config(expert, owner_id)["configurable"]["external_knowledge_catalog"] == []

    threads = (await client.get(root + "/threads", headers=owner)).json()
    history = root + f"/threads/{threads[0]['thread_id']}/history"
    assert "查采购制度" in (await client.get(history, headers=owner)).text
    assert (await client.get(history, headers=colleague)).status_code == 403

    memory = root + "/memory/atoms"
    recorded = await client.post(
        memory,
        headers=owner,
        json={
            "assertion": "优先查询采购制度",
            "entity_name": "采购偏好",
            "entity_type": "Fact",
            "kind": "Preference",
            "actor": "rule",
        },
    )
    assert recorded.status_code == 200, recorded.text
    assert "优先查询采购制度" in (await client.post(memory + "/list", headers=owner, json={})).text
    assert (await client.post(memory + "/list", headers=colleague, json={})).status_code == 403
