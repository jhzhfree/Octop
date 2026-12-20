"""Cross-project acceptance driven by EAC's disposable PostgreSQL/Redis fixture."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage

from octop.infra.agents.middleware.jira_discovery import (
    JiraToolDiscoveryMiddleware,
    jira_discovery_scope,
)
from octop.infra.db.repos.sso import WecomDirectoryMember
from octop.infra.enterprise_assistant.jira import build_jira_tools
from octop.infra.enterprise_assistant.jira_config import jira_profile
from octop.infra.identity.workload_mcp import authorized_workload
from tests.support.app import octop_client
from tests.support.auth import TEST_PASSWORD, auth_header, bootstrap_admin

pytestmark = pytest.mark.skipif(
    not os.environ.get("OCTOP_EAC_TEST_GATEWAY"), reason="requires EAC's live Jira fixture"
)


class _JiraModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@asynccontextmanager
async def _listen(app, origin, cert, key):
    address = urlsplit(origin)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=address.hostname,
            port=address.port,
            ssl_certfile=cert,
            ssl_keyfile=key,
            lifespan="off",
            log_level="warning",
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    pytest.fail("Octop TLS listener exited")
                await asyncio.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


async def test_private_experts_use_eac_project_and_employee_scope(
    tmp_octop_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = os.environ["OCTOP_EAC_TEST_ORIGIN"]
    gateway = os.environ["OCTOP_EAC_TEST_GATEWAY"]
    cert = os.environ["OCTOP_EAC_TEST_CERT"]
    endpoint = gateway + "/mcp/jira"
    identity_key = tmp_octop_home / "issuer.pem"
    identity_key.write_bytes(
        rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    status_key = tmp_octop_home / "eac-status.key"
    status_key.write_text(os.environ["OCTOP_EAC_TEST_STATUS_SECRET"], encoding="ascii")
    monkeypatch.setenv("OCTOP_WORKLOAD_ISSUER", origin + "/identity")
    monkeypatch.setenv("OCTOP_WORKLOAD_DB", str(tmp_octop_home / "workloads.sqlite3"))
    monkeypatch.setenv("OCTOP_WORKLOAD_SIGNING_KEY_FILE", str(identity_key))
    monkeypatch.setenv("OCTOP_WORKLOAD_STATUS_SECRET_FILE", str(status_key))
    monkeypatch.setenv("OCTOP_JIRA_MCP_CA_FILE", cert)

    async with (
        octop_client(tmp_octop_home) as (octop, server),
        _listen(octop._octop_app, origin, cert, os.environ["OCTOP_EAC_TEST_KEY"]),
        httpx.AsyncClient(
            base_url=gateway, verify=ssl.create_default_context(cafile=cert), trust_env=False
        ) as eac,
    ):
        await bootstrap_admin(octop, tmp_octop_home)
        admin = await auth_header(octop)
        assert server.services is not None
        repos = server.services.repos
        jira = "/api/admin/jira"
        assert (
            await octop.put(jira, headers=admin, json={"endpoint": endpoint})
        ).status_code == 204
        provider_response = await octop.put(
            "/api/auth/oauth/providers/wecom",
            headers=admin,
            json={
                "client_id": "jira-corp",
                "extra": {"agent_id": "100", "directory_required": True},
            },
        )
        assert provider_response.status_code == 200, provider_response.text
        directory = repos.sso_repo.get_by_kind("wecom")
        assert directory is not None
        members = {key: WecomDirectoryMember(True, key, ()) for key in ("plat", "fin")}
        entries = []
        for name in members:
            employee = await server.user_manager.create(
                username=name, password=TEST_PASSWORD, role="user"
            )
            repos.user_repo.upsert_sso_identity(employee.id, provider_id=directory.id, subject=name)
            expert = f"jira-{name}-expert"
            repos.agent_repo.create(agent_id=expert, user_id=employee.id, name=expert)
            entries.append((employee, expert))
        timepoint = time.time_ns()
        repos.sso_repo.publish_wecom_directory(directory, timepoint, members, [])

        def role_auth(role):
            return {"Authorization": "Bearer " + os.environ[f"OCTOP_EAC_TEST_{role.upper()}"]}

        state = (
            (await eac.get("/admin/v1/state", headers=role_auth("operator")))
            .raise_for_status()
            .json()["state"]
        )
        version = state["Version"]

        async def command(role, action, **fields):
            nonlocal version
            response = await eac.post(
                "/admin/v1/commands",
                headers=role_auth(role),
                json={"Action": action, "Version": version, "Reason": "Jira acceptance", **fields},
            )
            assert response.status_code == 200, (action, response.text)
            version += 1
            return response.json()

        bound = []
        for employee, expert in entries:
            binding = f"{jira}/bindings/{expert}"
            registered = (
                (await octop.put(binding, headers=admin, json={})).raise_for_status().json()
            )
            client_id = registered["client_id"]
            mapped = await command(
                "operator",
                "invite",
                ID=expert,
                Device={
                    "Agent": expert,
                    "App": "jira",
                    "Platform": "octop",
                    "Organization": "jira-corp",
                    "Owner": employee.username,
                    "Client": client_id,
                    "Subject": client_id,
                    "octopEmployeeId": employee.id,
                },
            )
            assert "invitation" not in mapped
            grants = {}
            for tool in ("get_jira_issue", "list_jira_issues"):
                subscription = await command(
                    "author",
                    "subscribe",
                    Grant={
                        "Instance": expert,
                        "Release": state["Active"][f"jira/{tool}"],
                        "Account": f"{employee.username}-account",
                        "Action": "both",
                        "Expires": int(time.time()) + 300,
                    },
                )
                grants[tool] = subscription["id"]
                await command("reviewer", "grant", ID=subscription["id"])

            authorization = await auth_header(octop, username=employee.username)
            checked = await octop.post(
                f"{binding}/test", headers=admin, params={"include_tools": True}
            )
            assert checked.json()["status"] == "ready", checked.text
            assert checked.json()["tools"] == {
                "get_jira_issue": "available",
                "list_jira_issues": "available",
            }
            project = employee.username.upper()
            projects = await octop.get(
                f"/api/agents/{expert}/chat/jira-projects", headers=authorization
            )
            assert projects.json() == {
                "status": "ready",
                "projects": [
                    {"project_key": project, "issue_lookup": True, "project_listing": True}
                ],
            }
            tools = {tool.name: tool for tool in build_jira_tools(repos, expert)}
            config = {"configurable": {"user": str(employee.id), "agent_id": expert}}
            issue = {"asset_id": project, "issue_key": f"{project}-42"}
            model = _JiraModel(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[{"name": "get_jira_issue", "args": issue, "id": "jira-call"}],
                    ),
                    AIMessage(content="Jira issue checked"),
                ]
            )
            chat = create_agent(
                model, list(tools.values()), middleware=[JiraToolDiscoveryMiddleware(repos, expert)]
            )
            with jira_discovery_scope():
                turn = await chat.ainvoke(
                    {"messages": [{"role": "user", "content": issue["issue_key"]}]}, config
                )
            (reply,) = [message for message in turn["messages"] if isinstance(message, ToolMessage)]
            result = json.loads(reply.content)
            assert result == {
                **issue,
                "summary": f"{project} fixture issue",
                "status": "In Progress",
                "issue_type": "Task",
            }
            recent = await tools["list_jira_issues"].ainvoke({"asset_id": project}, config=config)
            assert recent["issues"] == [
                {key: value for key, value in result.items() if key != "asset_id"}
            ]
            other = "FIN" if project == "PLAT" else "PLAT"
            assert await tools["get_jira_issue"].ainvoke(
                {"asset_id": other, "issue_key": f"{other}-42"}, config=config
            ) == {"error": "JIRA_ISSUE_UNAVAILABLE"}
            bound.append((employee, expert, authorization, client_id, tools, config, issue, grants))

        first, second = bound
        denied = await octop.get(f"/api/agents/{second[1]}/chat/jira-projects", headers=first[2])
        assert denied.status_code == 404
        assert await second[4]["get_jira_issue"].ainvoke(
            second[6], config={"configurable": {"user": str(first[0].id), "agent_id": second[1]}}
        ) == {"error": "JIRA_ACCESS_DENIED"}

        await command("operator", "revoke", ID=first[7]["get_jira_issue"])
        assert await first[4]["get_jira_issue"].ainvoke(first[6], config=first[5]) == {
            "error": "JIRA_ISSUE_UNAVAILABLE"
        }
        for employee, expert, _, client_id, tools, config, issue, _ in bound:
            profile = jira_profile(repos, expert, include_key=True)
            assert profile is not None
            async with authorized_workload(
                origin + "/identity",
                client_id,
                profile.key_file,
                cert,
                employee.id,
                agent_id=expert,
                resource=endpoint,
                private_key=profile.private_key,
            ) as (_, access):
                headers = {"Authorization": f"Bearer {access}"}
                discover = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
                assert (
                    await eac.post("/mcp/jira", headers=headers, json=discover)
                ).status_code == 200
                assert (
                    await eac.post("/v1/call/jira/get_jira_issue", headers=headers, json=issue)
                ).status_code == 401
                if employee.username == "plat":
                    assert (
                        await octop.delete(f"/api/identity/v1/workloads/{client_id}", headers=admin)
                    ).status_code == 204
                else:
                    repos.sso_repo.publish_wecom_directory(
                        directory, timepoint + 1, {"plat": members["plat"]}, []
                    )
                assert (
                    await eac.post("/mcp/jira", headers=headers, json=discover)
                ).status_code == 401
                assert await tools["get_jira_issue"].ainvoke(issue, config=config) == {
                    "error": "JIRA_ACCESS_DENIED"
                }
