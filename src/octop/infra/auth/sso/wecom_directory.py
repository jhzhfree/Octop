"""Synchronize the approved WeCom directory scope using a dedicated app secret."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from octop.infra.db.repos.sso import SsoRepo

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


async def _fetch(client: httpx.AsyncClient, corp_id: str, secret: str) -> dict[str, bool]:
    token_response = _json(
        await client.get(_ROOT + "/gettoken", params={"corpid": corp_id, "corpsecret": secret})
    )
    token = token_response.get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("WeCom directory token is missing")
    token_args = {"access_token": token}
    cursor = ""
    cursors = {cursor}
    ids: set[str] = set()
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
            ids.add(subject)
        cursor = page.get("next_cursor", "")
        if cursor == "":
            break
        if not isinstance(cursor, str) or cursor in cursors or len(cursors) >= 1000:
            raise ValueError("WeCom directory pagination is invalid")
        cursors.add(cursor)

    members: dict[str, bool] = {}
    for subject in sorted(ids):
        member = _json(
            await client.get(_ROOT + "/user/get", params={**token_args, "userid": subject})
        )
        status = member.get("status")
        if member.get("userid") != subject or type(status) is not int or status not in (1, 2, 4, 5):
            raise ValueError("WeCom directory member status is incomplete")
        members[subject] = status == 1
    return members


async def synchronize(repo: SsoRepo) -> dict[str, Any]:
    provider = repo.get_by_kind("wecom")
    path = os.getenv(_SECRET_FILE)
    if provider is None or not provider.client_id or not path:
        raise ValueError("Configure the WeCom Corp ID and directory secret file")
    try:
        secret = Path(path).read_text(encoding="utf-8").strip()
        if not secret:
            raise ValueError("WeCom directory secret is empty")
        started = time.time_ns()
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            members = await _fetch(client, provider.client_id, secret)
    except (OSError, httpx.HTTPError):
        raise ValueError("WeCom directory cannot be reached or read") from None
    return repo.publish_wecom_directory(provider, started, members)


async def refresh_directory(repo: SsoRepo) -> None:
    while True:
        try:
            provider = repo.get_by_kind("wecom")
            if provider is not None and provider.extra.get("directory_required") is True:
                await synchronize(repo)
        except asyncio.CancelledError:
            raise
        except Exception:
            # An HTTP exception can contain a sensitive query URL.
            logger.warning("WeCom directory refresh failed; retained the last complete snapshot")
        await asyncio.sleep(_SYNC_PERIOD)
