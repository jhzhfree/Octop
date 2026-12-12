"""Revalidate access while a Dashboard chat connection is open."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from typing import TYPE_CHECKING

from octop.api.common.agent import assert_agent_access
from octop.api.deps import resolve_user_from_token
from octop.infra.errors import ErrorCode, OctopError

if TYPE_CHECKING:
    from octop.infra.server import OctopServer
    from octop.infra.users.identity import User


ACCESS_RECHECK_SECONDS = 5.0
_ACCESS_CHECK_TIMEOUT_SECONDS = 5.0


def resolve_agent_chat_user(server: OctopServer, agent_id: str, token: str) -> User:
    user = resolve_user_from_token(server, token, fresh=True)
    assert_agent_access(server, agent_id, user)
    return user


async def check_chat_access(check: Callable[[], User]) -> User:
    """Run persisted user, session and resource checks off the event loop."""
    try:
        async with asyncio.timeout(_ACCESS_CHECK_TIMEOUT_SECONDS):
            return await asyncio.get_running_loop().run_in_executor(None, check)
    except OctopError:
        raise
    except Exception as exc:
        raise OctopError(ErrorCode.INTERNAL_ERROR, "chat access unavailable", status=503) from exc


async def wait_for_chat_access_loss(check: Callable[[], User]) -> OctopError:
    while True:
        await asyncio.sleep(ACCESS_RECHECK_SECONDS)
        try:
            await check_chat_access(check)
        except OctopError as exc:
            return exc


async def stream_authorized_chat_frames(
    frames: AsyncGenerator[str, None], check: Callable[[], User]
) -> AsyncGenerator[str, None]:
    """Stop streaming on access loss even while waiting for the next frame."""
    queued: asyncio.Queue[str | None] = asyncio.Queue(maxsize=1)

    async def produce() -> None:
        # Advancing and closing the source in one task preserves its ContextVars.
        async with aclosing(frames):
            async for frame in frames:
                await queued.put(frame)
        await queued.put(None)

    producer = asyncio.create_task(produce())
    watch = asyncio.create_task(wait_for_chat_access_loss(check))
    try:
        while True:
            read = asyncio.create_task(queued.get())
            try:
                done, _ = await asyncio.wait(
                    (read, watch, producer), return_when=asyncio.FIRST_COMPLETED
                )
                if watch in done:
                    raise watch.result()
                if producer in done:
                    producer.result()
                frame = await read
            finally:
                read.cancel()
                await asyncio.gather(read, return_exceptions=True)
            if frame is None:
                return
            yield frame
    finally:
        watch.cancel()
        producer.cancel()
        await asyncio.gather(watch, producer, return_exceptions=True)
