"""Octop private expert acceptance against EAC and a disposable OA adapter."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import time
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage

from octop.infra.auth.sso.crypto import decrypt_secret
from octop.infra.db.repos.sso import WecomDirectoryMember
from octop.infra.enterprise_assistant.oa import read_oa_settings
from octop.infra.identity.dpop import make_proof
from octop.infra.identity.workload_mcp import authorized_workload
from tests.support.app import octop_client
from tests.support.auth import TEST_PASSWORD, auth_header, bootstrap_admin
from tests.support.eac import configure_eac_identity, listen_eac_identity

pytestmark = pytest.mark.skipif(
    not os.environ.get("OCTOP_EAC_TEST_GATEWAY"), reason="requires EAC's live OA fixture"
)

READ, SUBMIT, STATUS = "get_oa_work_order", "submit_oa_processing", "get_oa_processing_status"
DISCOVER = "list_oa_access"


class _ToolModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


async def _chat(tools, config, name, arguments):
    model = _ToolModel(
        responses=[
            AIMessage(content="", tool_calls=[{"name": name, "args": arguments, "id": "oa-call"}]),
            AIMessage(content="OA request checked"),
        ]
    )
    turn = await create_agent(model, list(tools.values())).ainvoke(
        {
            "messages": [
                {"role": "user", "content": "Use my private expert to handle this OA request"}
            ]
        },
        config,
    )
    (reply,) = [message for message in turn["messages"] if isinstance(message, ToolMessage)]
    return json.loads(reply.content)


async def test_oa_private_expert_approval_and_receipt(
    tmp_octop_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_eac_identity(tmp_octop_home, monkeypatch, "oa")
    origin = os.environ["OCTOP_EAC_TEST_ORIGIN"]
    gateway, cert = os.environ["OCTOP_EAC_TEST_GATEWAY"], os.environ["OCTOP_EAC_TEST_CERT"]
    endpoint = gateway + "/mcp/oa"
    settings_url = "/api/admin/oa"
    async with (
        octop_client(tmp_octop_home) as (octop, server),
        listen_eac_identity(octop._octop_app),
        httpx.AsyncClient(
            base_url=gateway, verify=ssl.create_default_context(cafile=cert), trust_env=False
        ) as eac,
    ):
        await bootstrap_admin(octop, tmp_octop_home)
        admin = await auth_header(octop)
        assert server.services is not None and server.app_runtime is not None
        repos = server.services.repos
        assert (
            await octop.put(settings_url, headers=admin, json={"endpoint": gateway + "/mcp/jira"})
        ).status_code == 422
        assert (
            await octop.put(settings_url, headers=admin, json={"endpoint": endpoint})
        ).status_code == 204
        (
            await octop.put(
                "/api/auth/oauth/providers/wecom",
                headers=admin,
                json={
                    "client_id": "oa-corp",
                    "extra": {"agent_id": "100", "directory_required": True},
                },
            )
        ).raise_for_status()
        directory = repos.sso_repo.get_by_kind("wecom")
        assert directory is not None
        employees = {}
        for username in ("plat", "fin"):
            user = await server.user_manager.create(
                username=username, password=TEST_PASSWORD, role="user"
            )
            repos.user_repo.upsert_sso_identity(user.id, provider_id=directory.id, subject=username)
            employees[username] = user
        assert [employees[name].id for name in ("plat", "fin")] == [
            2,
            3,
        ]  # Fixed mock OA assignees.
        members = {name: WecomDirectoryMember(True, name, ()) for name in employees}
        repos.sso_repo.publish_wecom_directory(directory, time.time_ns(), members, [])
        assert (
            await octop.get(settings_url, headers=await auth_header(octop, username="plat"))
        ).status_code == 403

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
                json={"Action": action, "Version": version, "Reason": "OA acceptance", **fields},
            )
            assert response.status_code == 200, (action, response.text)
            version += 1
            return response.json()

        contexts, tools_by_user = {}, {}
        for username, user in employees.items():
            expert = f"oa-{username}-expert"
            repos.agent_repo.create(agent_id=expert, user_id=user.id, name=expert)
            binding = (
                (await octop.put(f"{settings_url}/bindings/{expert}", headers=admin, json={}))
                .raise_for_status()
                .json()
            )
            assert binding["employee_id"] == user.id
            await command(
                "operator",
                "invite",
                ID=expert,
                Device={
                    "Agent": expert,
                    "App": "oa",
                    "Platform": "octop",
                    "Organization": "oa-corp",
                    "Owner": username,
                    "Client": binding["client_id"],
                    "Subject": binding["client_id"],
                    "octopEmployeeId": user.id,
                    "octopService": "oa",
                    "RequireProof": True,
                },
            )
            for tool in (READ, SUBMIT):
                grant = await command(
                    "author",
                    "subscribe",
                    Grant={
                        "Instance": expert,
                        "Release": state["Active"][f"oa/{tool}"],
                        "Account": f"{username}-oa",
                        "Action": "both",
                        "Expires": int(time.time()) + 300,
                    },
                )
                await command("reviewer", "grant", ID=grant["id"])
            row = repos.agent_repo.get(expert)
            assert row is not None
            runtime = server.app_runtime.agent_registry._agent_runtime_bundle(row)[0]
            tools_by_user[username] = {
                tool.name: tool
                for tool in runtime.tools
                if tool.name in (DISCOVER, READ, SUBMIT, STATUS)
            }
            assert set(tools_by_user[username]) == {DISCOVER, READ, SUBMIT, STATUS}
            contexts[username] = {"configurable": {"user": str(user.id), "agent_id": expert}}
        assert (await octop.get(settings_url, headers=admin)).json()["endpoint"] == endpoint

        async def invoke(name, arguments, username="plat"):
            return await tools_by_user[username][name].ainvoke(arguments, config=contexts[username])

        assert (await invoke(DISCOVER, {}))["projects"] == {"PLAT": [READ, SUBMIT, STATUS]}
        plat = {"asset_id": "PLAT", "work_order_id": "PLAT-42"}
        fin = {"asset_id": "FIN", "work_order_id": "FIN-42"}
        assert await _chat(tools_by_user["plat"], contexts["plat"], READ, plat) == {
            **plat,
            "version": 1,
            "status": "OPEN",
            "summary": "PLAT-42 OA work order",
        }
        assert (await invoke(READ, fin, "fin"))["status"] == "OPEN"
        for unauthorized in (
            fin,
            {**plat, "work_order_id": "FIN-42"},
            {**plat, "work_order_id": "PLAT-99"},
        ):
            assert await invoke(READ, unauthorized) == {"error": "OA_ACCESS_DENIED"}
        assert await tools_by_user["plat"][READ].ainvoke(
            plat, config={"configurable": {**contexts["plat"]["configurable"], "user": "3"}}
        ) == {"error": "OA_ACCESS_DENIED"}

        args = {**plat, "expected_version": 1, "action": "COMPLETE", "comment": "Verified"}
        assert await invoke(SUBMIT, {**args, **fin}) == {"error": "OA_ACCESS_DENIED"}
        assert await invoke(SUBMIT, {**args, "work_order_id": "PLAT-99"}) == {
            "error": "OA_ACCESS_DENIED"
        }
        assert await invoke(SUBMIT, {**args, "expected_version": 2}) == {
            "error": "OA_WORK_ORDER_VERSION_CHANGED"
        }
        pending = await _chat(tools_by_user["plat"], contexts["plat"], SUBMIT, args)
        assert pending["status"] == "PENDING_APPROVAL"
        duplicates = await asyncio.gather(*(invoke(SUBMIT, args) for _ in range(6)))
        assert duplicates == [pending] * 6
        assert await invoke(SUBMIT, {**args, "action": "RETURN"}) == {
            "error": "OA_APPLICATION_CONFLICT"
        }
        assert (await invoke(READ, plat))["status"] == "OPEN"

        async def job(invocation_id):
            jobs = (
                (await eac.get("/admin/v1/jobs", headers=role_auth("reviewer")))
                .raise_for_status()
                .json()
            )
            return next(row for row in jobs if row["id"] == invocation_id)

        async def decide(invocation_id, action, role):
            current = await job(invocation_id)
            return await eac.post(
                "/admin/v1/decisions",
                headers=role_auth(role),
                json={
                    "ID": invocation_id,
                    "Digest": current["digest"],
                    "Action": action,
                    "Reason": "OA acceptance",
                },
            )

        async def wait_for(invocation_id, statuses, *, expert_status=True):
            async with asyncio.timeout(15):
                while True:
                    row = (
                        await invoke(STATUS, {"invocation_id": invocation_id})
                        if expert_status
                        else await job(invocation_id)
                    )
                    assert "error" not in row, row
                    if row["status"] in statuses:
                        return row
                    assert row["status"] in {
                        "PENDING_APPROVAL",
                        "QUEUED",
                        "LEASED",
                        "DISPATCHING",
                        "UNKNOWN",
                    }, row
                    await asyncio.sleep(0.12)

        invocation = pending["invocation_id"]
        assert await invoke(STATUS, {"invocation_id": invocation}, "fin") == {
            "error": "OA_ACCESS_DENIED"
        }
        assert (await decide(invocation, "approve", "author")).status_code == 403
        (await decide(invocation, "approve", "reviewer")).raise_for_status()
        (await decide(invocation, "approve", "reviewer")).raise_for_status()
        complete = await wait_for(invocation, {"SUCCESS"})
        assert complete["receipt_id"] > 0 and await invoke(SUBMIT, args) == complete
        assert (await invoke(READ, plat))["status"] == "COMPLETED"

        lost = {**args, "work_order_id": "PLAT-43", "action": "RETURN"}
        uncertain_id = (await invoke(SUBMIT, lost))["invocation_id"]
        (await decide(uncertain_id, "approve", "reviewer")).raise_for_status()
        await wait_for(uncertain_id, {"UNKNOWN"}, expert_status=False)
        # The first lookup returns a different request ID. EAC keeps UNKNOWN until a matching receipt arrives.
        assert await invoke(STATUS, {"invocation_id": uncertain_id}) == {
            "invocation_id": uncertain_id,
            "status": "UNKNOWN",
        }
        recovered = await wait_for(uncertain_id, {"SUCCESS"})
        assert recovered["receipt_id"] > 0 and recovered["receipt_id"] != complete["receipt_id"]
        assert await invoke(SUBMIT, lost) == recovered
        assert (await invoke(READ, {**plat, "work_order_id": "PLAT-43"}))["status"] == "RETURNED"

        admin_id = (await invoke(SUBMIT, {**args, "work_order_id": "PLAT-45"}))["invocation_id"]
        (await decide(admin_id, "approve", "reviewer")).raise_for_status()
        await wait_for(admin_id, {"UNKNOWN"}, expert_status=False)
        receipt = (await decide(admin_id, "reconcile", "operator")).raise_for_status().json()
        assert receipt["status"] == "SUCCESS"
        assert (await invoke(STATUS, {"invocation_id": admin_id}))["receipt_id"] == receipt[
            "receipt"
        ]

        expert = "oa-plat-expert"
        binding = read_oa_settings(repos).active_binding(repos, expert)
        assert binding is not None
        signing_key = serialization.load_pem_private_key(
            decrypt_secret(repos.secret_repo, binding.encrypted_key.encode()).encode(),
            password=None,
        )
        assert isinstance(signing_key, rsa.RSAPrivateKey)
        revoked_id = (await invoke(SUBMIT, {**args, "work_order_id": "PLAT-44"}))["invocation_id"]
        async with authorized_workload(
            origin + "/identity",
            binding.client_id,
            "",
            cert,
            employees["plat"].id,
            agent_id=expert,
            resource=endpoint,
            dpop_key=signing_key,
        ) as (_, access):
            request = {"jsonrpc": "2.0", "method": "ping", "id": "proof-acceptance"}
            assert (
                await eac.post(
                    endpoint, json=request, headers={"Authorization": f"Bearer {access}"}
                )
            ).status_code == 401
            proof = make_proof(signing_key, endpoint, access)
            headers = {"Authorization": f"DPoP {access}", "DPoP": proof}
            (await eac.post(endpoint, json=request, headers=headers)).raise_for_status()
            assert (await eac.post(endpoint, json=request, headers=headers)).status_code == 401

            (await decide(revoked_id, "approve", "reviewer")).raise_for_status()
            members["plat"] = WecomDirectoryMember(False, "plat", ())
            repos.sso_repo.publish_wecom_directory(directory, time.time_ns(), members, [])
            fresh = {**headers, "DPoP": make_proof(signing_key, endpoint, access)}
            assert (await eac.post(endpoint, json=request, headers=fresh)).status_code == 401
        await wait_for(revoked_id, {"DENIED"}, expert_status=False)
        assert await invoke(STATUS, {"invocation_id": invocation}) == {"error": "OA_ACCESS_DENIED"}
        assert (
            await octop.delete(
                f"{settings_url}/bindings/{expert}",
                headers=admin,
                params={"client_id": binding.client_id},
            )
        ).status_code == 204
