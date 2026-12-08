from __future__ import annotations

import time

import httpx
import pytest

from octop.infra.auth.sso.wecom_directory import _fetch
from tests.support.auth import auth_header


async def test_reads_paginated_directory_and_applies_member_status():
    seen = []

    def upstream(request):
        path = request.url.path
        if path.endswith("/gettoken"):
            return httpx.Response(200, json={"errcode": 0, "access_token": "test-only"})
        if path.endswith("/list_id"):
            seen.append(path)
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "dept_user": [{"userid": "employee-a" if len(seen) == 1 else "employee-b"}],
                    "next_cursor": "second" if len(seen) == 1 else "",
                },
            )
        subject = request.url.params["userid"]
        return httpx.Response(
            200, json={"errcode": 0, "userid": subject, "status": 1 if subject.endswith("a") else 2}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        assert await _fetch(client, "corp", "fixture") == {"employee-a": True, "employee-b": False}


async def test_directory_sync_revokes_existing_employee_session(env, monkeypatch, tmp_path):
    import octop.infra.auth.sso.wecom_directory as directory

    client, server, admin = env
    user = await server.user_manager.create(username="employee", password="TestPass12", role="user")
    employee = await auth_header(client, username="employee")
    provider = await client.put(
        "/api/auth/oauth/providers/wecom",
        headers=admin,
        json={"client_id": "corp", "extra": {"agent_id": "100", "directory_required": True}},
    )
    assert provider.status_code == 200, provider.text
    row = server.services.sso_repo.get_by_kind("wecom")
    server.services.user_repo.upsert_sso_identity(user.id, provider_id=row.id, subject="worker")
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 403

    secret_file = tmp_path / "directory-secret"
    secret_file.write_text("fixture", encoding="utf-8")
    monkeypatch.setenv("OCTOP_WECOM_DIRECTORY_SECRET_FILE", str(secret_file))

    async def upstream(_, corp_id, secret):
        assert (corp_id, secret) == ("corp", "fixture")
        return {"worker": True}

    monkeypatch.setattr(directory, "_fetch", upstream)
    sync_path = "/api/auth/oauth/providers/wecom/directory"
    synced = await client.post(sync_path, headers=admin)
    assert synced.status_code == 200, synced.text
    assert synced.json()["member_count"] == 1
    employee = await auth_header(client, username="employee")
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 200

    async def broken(_):
        raise ValueError("directory page is incomplete")

    monkeypatch.setattr(directory, "synchronize", broken)
    response = await client.post(sync_path, headers=admin)
    assert response.status_code == 502
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 200

    repo = server.services.sso_repo
    start = time.time_ns()
    repo.publish_wecom_directory(row, start + 1, {})
    with pytest.raises(ValueError, match="newer sync"):
        repo.publish_wecom_directory(row, start, {"worker": True})
    assert (await client.get("/api/auth/me", headers=employee)).status_code == 403
    assert (await client.get("/api/auth/me", headers=admin)).status_code == 200
