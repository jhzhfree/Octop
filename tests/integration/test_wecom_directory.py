from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from octop.infra.auth.sso.wecom_directory import _fetch
from octop.infra.db.repos.sso import WecomDirectoryDepartment, WecomDirectoryMember
from tests.support.auth import auth_header


async def test_reads_paginated_directory_and_applies_member_status():
    seen = []

    def upstream(request):
        path = request.url.path
        if path.endswith("/gettoken"):
            return httpx.Response(200, json={"errcode": 0, "access_token": "test-only"})
        if path.endswith("/department/list"):
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "department": [
                        {"id": 1, "parentid": 0, "name": "总部"},
                        {"id": 2, "parentid": 1, "name": "采购"},
                    ],
                },
            )
        if path.endswith("/list_id"):
            seen.append(path)
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "dept_user": [{"userid": "employee-a", "department": [1]}]
                    if len(seen) == 1
                    else [
                        {"userid": "employee-a", "department": [2, 999]},
                        {"userid": "employee-b", "department": [2]},
                    ],
                    "next_cursor": "second" if len(seen) == 1 else "",
                },
            )
        subject = request.url.params["userid"]
        return httpx.Response(
            200,
            json={
                "errcode": 0,
                "userid": subject,
                "name": subject,
                "status": 1 if subject.endswith("a") else 2,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        members, departments = await _fetch(client, "corp", "fixture")
        assert members == {
            "employee-a": WecomDirectoryMember(True, "employee-a", (1, 2)),
            "employee-b": WecomDirectoryMember(False, "employee-b", (2,)),
        }
        assert departments == [
            WecomDirectoryDepartment(1, 0, "总部"),
            WecomDirectoryDepartment(2, 1, "采购"),
        ]


async def test_directory_sync_revokes_existing_employee_session(env, monkeypatch):
    import octop.infra.auth.sso.wecom_directory as directory

    client, server, admin = env
    user = await server.user_manager.create(username="employee", password="TestPass12", role="user")
    employee = await auth_header(client, username="employee")
    provider = await client.put(
        "/api/auth/oauth/providers/wecom",
        headers=admin,
        json={
            "client_id": "corp",
            "directory_secret": "profile-fixture-key",
            "extra": {
                "agent_id": "100",
                "directory_required": True,
                "directory_sync_enabled": True,
            },
        },
    )
    assert provider.status_code == 200, provider.text
    assert "profile-fixture-key" not in provider.text
    row = server.services.sso_repo.get_by_kind("wecom")
    assert server.services.sso_repo.wecom_directory_secret(row) != b"profile-fixture-key"
    server.services.user_repo.upsert_sso_identity(user.id, provider_id=row.id, subject="worker")
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 403

    async def upstream(_, corp_id, secret):
        assert (corp_id, secret) == ("corp", "profile-fixture-key")
        return {"worker": WecomDirectoryMember(True, "周宁", (2,))}, [
            WecomDirectoryDepartment(1, 0, "总部"),
            WecomDirectoryDepartment(2, 1, "采购"),
        ]

    monkeypatch.setattr(directory, "_fetch", upstream)
    sync_path = "/api/auth/oauth/providers/wecom/directory"
    synced = await client.post(sync_path, headers=admin)
    assert synced.status_code == 200, synced.text
    assert synced.json()["member_count"] == 1
    assert synced.json()["department_count"] == 2
    assert synced.json()["scheduled"] and synced.json()["credential_source"] == "managed"
    listing = await client.get(sync_path + "/entries?limit=1", headers=admin)
    assert listing.json() == {
        "members": [
            {
                "subject": "worker",
                "display_name": "周宁",
                "enabled": True,
                "department_ids": [2],
                "user_id": user.id,
            }
        ],
        "departments": [
            {"id": 1, "parent_id": 0, "name": "总部"},
            {"id": 2, "parent_id": 1, "name": "采购"},
        ],
        "has_more": False,
    }
    employee = await auth_header(client, username="employee")
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 200
    assert (await client.get(sync_path + "/entries", headers=employee)).status_code == 403

    async def broken(*_):
        raise ValueError("directory page is incomplete")

    monkeypatch.setattr(directory, "synchronize", broken)
    response = await client.post(sync_path, headers=admin)
    assert response.status_code == 502
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 200
    assert (
        await client.get(sync_path + "/entries?limit=1", headers=admin)
    ).json() == listing.json()

    repo = server.services.sso_repo
    start = time.time_ns()
    stored = repo.wecom_directory_secret(row)
    repo.publish_wecom_directory(row, start + 1, {}, [], expected_secret=stored)
    with pytest.raises(ValueError, match="newer sync"):
        repo.publish_wecom_directory(
            row, start, {"worker": WecomDirectoryMember(True)}, [], expected_secret=stored
        )
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 403
    assert (await client.get("/api/auth/me", headers=admin)).status_code == 200


async def test_scheduled_directory_sync_works_without_enforcing_login_and_keeps_file_credentials(
    env, monkeypatch, tmp_path
):
    from octop.infra.auth.sso import wecom_directory as directory

    client, server, admin = env
    secret_file = tmp_path / "directory-secret"
    secret_file.write_text("file-fixture", encoding="utf-8")
    monkeypatch.setenv("OCTOP_WECOM_DIRECTORY_SECRET_FILE", str(secret_file))
    configured = await client.put(
        "/api/auth/oauth/providers/wecom",
        headers=admin,
        json={"client_id": "corp", "extra": {"agent_id": "100", "directory_sync_enabled": True}},
    )
    configured.raise_for_status()
    completed = asyncio.Event()

    async def upstream(_, corp_id, secret):
        assert (corp_id, secret) == ("corp", "file-fixture")
        completed.set()
        return {"worker": WecomDirectoryMember(True, "员工", (1,))}, [
            WecomDirectoryDepartment(1, 0, "总部")
        ]

    monkeypatch.setattr(directory, "_fetch", upstream)
    task = asyncio.create_task(
        directory.refresh_directory(server.services.sso_repo, server.services.secret_repo)
    )
    try:
        await asyncio.wait_for(completed.wait(), 2)
        status = (
            await client.get("/api/auth/oauth/providers/wecom/directory", headers=admin)
        ).json()
        assert status["scheduled"] and not status["required"]
        assert status["department_count"] == 1 and status["credential_source"] == "file"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
