"""Synchronize the approved WeCom directory scope using a dedicated app secret."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from cryptography.fernet import InvalidToken

from octop.infra.auth.sso.crypto import decrypt_secret
from octop.infra.db.repos.secrets import SecretRepo
from octop.infra.db.repos.sso import SsoRepo, WecomDirectoryDepartment, WecomDirectoryMember

logger = logging.getLogger(__name__)
_SECRET_FILE = "OCTOP_WECOM_DIRECTORY_SECRET_FILE"
_ROOT = "https://qyapi.weixin.qq.com/cgi-bin"
_SYNC_PERIOD = 900


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ValueError("WeCom directory API is unavailable") from exc
    if not isinstance(payload, dict) or payload.get("errcode") != 0:
        raise ValueError("WeCom directory API refused the request")
    return payload


def _ids(value: Any) -> tuple[int, ...]:
    if not isinstance(value, list) or any(
        type(item) is not int or not 0 < item < 2**63 for item in value
    ):
        raise ValueError("WeCom member departments are invalid")
    return tuple(value)


async def _fetch(
    client: httpx.AsyncClient, corp_id: str, secret: str
) -> tuple[dict[str, WecomDirectoryMember], list[WecomDirectoryDepartment]]:
    token_response = _json(
        await client.get(_ROOT + "/gettoken", params={"corpid": corp_id, "corpsecret": secret})
    )
    token = token_response.get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("WeCom directory token is missing")
    token_args = {"access_token": token}
    response = _json(await client.get(_ROOT + "/department/list", params=token_args))
    rows = response.get("department")
    if not isinstance(rows, list):
        raise ValueError("WeCom departments are missing")
    departments: dict[int, WecomDirectoryDepartment] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("WeCom department is invalid")
        identifier, parent, name = row.get("id"), row.get("parentid"), row.get("name")
        if (
            type(identifier) is not int
            or not 0 < identifier < 2**63
            or identifier in departments
            or type(parent) is not int
            or not 0 <= parent < 2**63
            or parent == identifier
            or not isinstance(name, str)
            or not name.strip()
            or len(name) > 255
        ):
            raise ValueError("WeCom department is invalid")
        departments[identifier] = WecomDirectoryDepartment(identifier, parent, name)

    cursor = ""
    cursors = {cursor}
    bindings: dict[str, set[int]] = {}
    while True:
        page = _json(
            await client.post(
                _ROOT + "/user/list_id",
                params=token_args,
                json={"cursor": cursor, "limit": 100},
            )
        )
        entries = page.get("dept_user")
        if not isinstance(entries, list):
            raise ValueError("WeCom directory page is incomplete")
        for row in entries:
            subject = row.get("userid") if isinstance(row, dict) else None
            if not isinstance(subject, str) or not subject.strip() or len(subject) > 255:
                raise ValueError("WeCom directory member is invalid")
            bindings.setdefault(subject, set()).update(_ids(row.get("department", [])))
        cursor = page.get("next_cursor", "")
        if cursor == "":
            break
        if not isinstance(cursor, str) or cursor in cursors or len(cursors) >= 1000:
            raise ValueError("WeCom directory pagination is invalid")
        cursors.add(cursor)

    async def read_member(subject: str) -> WecomDirectoryMember:
        member = _json(
            await client.get(_ROOT + "/user/get", params={**token_args, "userid": subject})
        )
        status = member.get("status")
        if member.get("userid") != subject or type(status) is not int or status not in (1, 2, 4, 5):
            raise ValueError("WeCom directory member status is incomplete")
        name = member.get("name") or ""
        if not isinstance(name, str) or len(name) > 255:
            raise ValueError("WeCom member name is invalid")
        # Only import departments visible to the same directory application.
        ids = bindings[subject] | set(_ids(member.get("department", [])))
        return WecomDirectoryMember(status == 1, name, tuple(sorted(ids & departments.keys())))

    subjects = sorted(bindings)
    members: dict[str, WecomDirectoryMember] = {}
    for start in range(0, len(subjects), 8):
        batch = subjects[start : start + 8]
        results = await asyncio.gather(
            *(read_member(subject) for subject in batch), return_exceptions=True
        )
        for subject, result in zip(batch, results, strict=True):
            if isinstance(result, BaseException):
                raise result
            members[subject] = result
    return members, list(departments.values())


def directory_status(repo: SsoRepo) -> dict[str, Any]:
    provider = repo.get_by_kind("wecom")
    stored = provider is not None and repo.wecom_directory_secret(provider) is not None
    source = "managed" if stored else "file" if os.getenv(_SECRET_FILE) else None
    return {**repo.wecom_directory_status(), "credential_source": source, "interval_minutes": 15}


async def synchronize(repo: SsoRepo, secrets: SecretRepo) -> dict[str, Any]:
    provider = repo.get_by_kind("wecom")
    if provider is None or not provider.client_id:
        raise ValueError("Configure the WeCom Corp ID and directory credential")
    stored = repo.wecom_directory_secret(provider)
    path = os.getenv(_SECRET_FILE)
    if stored is None and not path:
        raise ValueError("Configure the WeCom directory credential")
    try:
        secret = (
            decrypt_secret(secrets, stored)
            if stored is not None
            else Path(path or "").read_text(encoding="utf-8").strip()
        )
        if not secret:
            raise ValueError("WeCom directory secret is empty")
        started = time.time_ns()
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            members, departments = await _fetch(client, provider.client_id, secret)
    except (OSError, InvalidToken, httpx.HTTPError):
        raise ValueError("WeCom directory cannot be reached or read") from None
    repo.publish_wecom_directory(provider, started, members, departments, expected_secret=stored)
    return directory_status(repo)


async def refresh_directory(repo: SsoRepo, secrets: SecretRepo) -> None:
    loop = asyncio.get_running_loop()
    next_attempt = 0.0
    while True:
        try:
            provider = repo.get_by_kind("wecom")
            if provider is not None and any(
                provider.extra.get(key) is True
                for key in ("directory_required", "directory_sync_enabled")
            ):
                if loop.time() >= next_attempt:
                    next_attempt = loop.time() + _SYNC_PERIOD
                    await synchronize(repo, secrets)
            else:
                next_attempt = 0.0
        except asyncio.CancelledError:
            raise
        except Exception:
            # An HTTP exception can contain a sensitive query URL.
            logger.warning("WeCom directory refresh failed; retained the last complete snapshot")
        await asyncio.sleep(30)
