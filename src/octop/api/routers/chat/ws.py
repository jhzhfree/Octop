"""Dashboard chat over WebSocket — routes turns through Gateway / GlobalProcessor."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.websockets import WebSocketState

from octop.api.deps import resolve_user_from_token
from octop.api.routers.chat.access import (
    check_chat_access,
    resolve_agent_chat_user,
    wait_for_chat_access_loss,
)
from octop.api.routers.chat.models import UserTurnWsFrame
from octop.api.routers.chat.sse import json_chunk_default
from octop.api.routers.chat.turn import (
    build_dashboard_inbound,
    prepare_dashboard_turn,
    turn_has_content,
)
from octop.infra.bridge.ids import parse_bridge_agent_id
from octop.infra.errors import ErrorCode, OctopError
from octop.infra.gateway.ws import WS_CHANNEL_ID
from octop.infra.users.identity import User

logger = logging.getLogger(__name__)

router = APIRouter()


async def _close_for_access_loss(websocket: WebSocket, error: OctopError) -> None:
    code = {
        ErrorCode.AUTH_FAILED: 4001,
        ErrorCode.TOKEN_EXPIRED: 4001,
        ErrorCode.USER_DISABLED: 4001,
        ErrorCode.FORBIDDEN: 4003,
        ErrorCode.BRIDGE_NOT_FOUND: 4003,
        ErrorCode.AGENT_NOT_FOUND: 4404,
    }.get(error.code, 1011)
    reason = f"auth: {error.code.value}" if code == 4001 else error.code.value
    with contextlib.suppress(RuntimeError, WebSocketDisconnect):
        await websocket.close(code=code, reason=reason)


async def _relay_while_authorized(
    websocket: WebSocket,
    check: Callable[[], User],
    relay: Callable[[], Awaitable[None]],
) -> None:
    watch = asyncio.create_task(wait_for_chat_access_loss(check))
    receiving = asyncio.ensure_future(relay())
    try:
        done, _ = await asyncio.wait((watch, receiving), return_when=asyncio.FIRST_COMPLETED)
        if watch in done:
            await _close_for_access_loss(websocket, watch.result())
        else:
            receiving.result()
    except OctopError as exc:
        await _close_for_access_loss(websocket, exc)
    finally:
        watch.cancel()
        receiving.cancel()
        await asyncio.gather(watch, receiving, return_exceptions=True)


@router.websocket("/agents/{agent_id}/chat/ws")
async def dashboard_chat_ws(
    websocket: WebSocket,
    agent_id: str,
    token: str | None = Query(default=None),
) -> None:
    """Bidirectional Dashboard chat. Wire protocol mirrors harness stream chunks."""
    server = websocket.app.state.octop_server
    if not token:
        await websocket.close(code=4001, reason="missing token")
        return

    bridge_ref = parse_bridge_agent_id(agent_id)
    if bridge_ref is not None:
        try:
            user = await check_chat_access(
                partial(resolve_user_from_token, server, token, fresh=True)
            )
        except OctopError as exc:
            await _close_for_access_loss(websocket, exc)
            return
        await _bridge_chat_ws(websocket, server=server, user=user, token=token, ref=bridge_ref)
        return

    check = partial(resolve_agent_chat_user, server, agent_id, token)
    try:
        await check_chat_access(check)
    except OctopError as exc:
        await _close_for_access_loss(websocket, exc)
        return

    assert server.app_runtime is not None  # noqa: S101
    gateway = server.app_runtime.gateway
    hub = gateway.ws_hub
    channel_manager = gateway.channel_manager
    if channel_manager is None:
        await websocket.close(code=1011, reason="gateway not ready")
        return

    connection_id = uuid.uuid4().hex
    await websocket.accept()

    async def send_frame(frame: dict[str, Any]) -> None:
        if websocket.application_state != WebSocketState.CONNECTED:
            return
        await websocket.send_text(
            json.dumps(frame, ensure_ascii=False, default=json_chunk_default),
        )

    hub.register(connection_id, send_frame)

    async def relay() -> None:
        while websocket.application_state == WebSocketState.CONNECTED:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {"type": "user_turn", "text": raw}

            if not isinstance(payload, dict):
                continue

            msg_type = str(payload.get("type") or "user_turn")
            if msg_type == "ping":
                await send_frame({"type": "pong"})
                continue
            user = await check_chat_access(check)

            if msg_type == "subscribe":
                thread_id = str(payload.get("thread_id") or "").strip()
                if not thread_id:
                    await send_frame({"type": "error", "message": "subscribe requires thread_id"})
                    continue
                row = gateway.thread_registry.get_thread(thread_id)
                if row is None or row.agent_id != agent_id or row.user_id != user.id:
                    await send_frame(
                        {"type": "error", "message": f"thread {thread_id!r} not found"},
                    )
                    continue
                hub.subscribe(thread_id, connection_id)
                await send_frame(
                    {
                        "type": "turn_status",
                        "thread_id": thread_id,
                        "active": hub.is_turn_active(thread_id),
                    },
                )
                continue

            if msg_type == "cancel":
                thread_id = str(payload.get("thread_id") or "").strip()
                if not thread_id:
                    await send_frame({"type": "error", "message": "cancel requires thread_id"})
                    continue
                row = gateway.thread_registry.get_thread(thread_id)
                if row is None or row.agent_id != agent_id or row.user_id != user.id:
                    await send_frame(
                        {"type": "error", "message": f"thread {thread_id!r} not found"},
                    )
                    continue
                server.app_runtime.agent_registry.cancel_stream(agent_id, thread_id)
                continue

            if msg_type != "user_turn":
                await send_frame({"type": "error", "message": f"unknown message type: {msg_type}"})
                continue

            try:
                frame = UserTurnWsFrame.model_validate({**payload, "type": "user_turn"})
            except ValidationError as exc:
                await send_frame({"type": "error", "message": str(exc)})
                await send_frame({"type": "done"})
                continue

            turn = frame.to_turn_body()
            if not turn_has_content(turn):
                await send_frame({"type": "error", "message": "empty message"})
                await send_frame({"type": "done"})
                continue

            try:
                prepared = await prepare_dashboard_turn(
                    server,
                    agent_id=agent_id,
                    user=user,
                    turn=turn,
                )
            except OctopError as exc:
                await send_frame({"type": "error", "message": str(exc)})
                await send_frame({"type": "done"})
                continue

            inbound = build_dashboard_inbound(
                agent_id=agent_id,
                user_id=user.id,
                prepared=prepared,
                turn=turn,
                ws_connection_id=connection_id,
                user_is_admin=bool(getattr(user, "is_admin", False)),
            )
            hub.subscribe(prepared.thread_id, connection_id)
            channel_manager.enqueue(WS_CHANNEL_ID, inbound)

    try:
        await _relay_while_authorized(websocket, check, relay)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("dashboard chat ws error agent=%s", agent_id)
        if websocket.application_state == WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await send_frame({"type": "error", "message": "internal error"})
    finally:
        # Disconnect must not cancel an in-flight turn — clients may reconnect and
        # subscribe to continue receiving subsequent chunks (weak stream resume).
        hub.unregister(connection_id)
        if websocket.application_state == WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await websocket.close()


async def _bridge_chat_ws(
    websocket: WebSocket,
    *,
    server: Any,
    user: User,
    token: str,
    ref: Any,
) -> None:
    """Relay dashboard chat frames to a remote agent over Bridge WS."""
    rt = server.app_runtime
    mgr = getattr(rt, "bridge_manager", None) if rt is not None else None
    if mgr is None:
        await websocket.close(code=1011, reason="bridge not ready")
        return
    try:
        mgr.get_owned(ref.connection_id, user.id)
        mgr.require_session(ref.connection_id)
    except OctopError as exc:
        await websocket.close(code=1011, reason=str(exc.code.value))
        return

    def check() -> User:
        fresh_user = resolve_user_from_token(server, token, fresh=True)
        mgr.get_owned(ref.connection_id, fresh_user.id)
        return fresh_user

    await websocket.accept()

    async def send_frame(frame: dict[str, Any]) -> None:
        if websocket.application_state != WebSocketState.CONNECTED:
            return
        await websocket.send_text(
            json.dumps(frame, ensure_ascii=False, default=json_chunk_default),
        )

    async def relay() -> None:
        while websocket.application_state == WebSocketState.CONNECTED:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {"type": "user_turn", "text": raw}
            if not isinstance(payload, dict):
                continue
            msg_type = str(payload.get("type") or "user_turn")
            if msg_type == "ping":
                await send_frame({"type": "pong"})
                continue
            user = await check_chat_access(check)
            if msg_type == "subscribe":
                # History/live resume stays on the peer; acknowledge without local hub.
                thread_id = str(payload.get("thread_id") or "").strip()
                await send_frame(
                    {
                        "type": "turn_status",
                        "thread_id": thread_id,
                        "active": False,
                    }
                )
                continue
            if msg_type == "cancel":
                await send_frame({"type": "error", "message": "cancel not supported on bridge yet"})
                continue
            if msg_type != "user_turn":
                await send_frame({"type": "error", "message": f"unknown message type: {msg_type}"})
                continue
            try:
                frame = UserTurnWsFrame.model_validate({**payload, "type": "user_turn"})
            except ValidationError as exc:
                await send_frame({"type": "error", "message": str(exc)})
                await send_frame({"type": "done"})
                continue
            turn = frame.to_turn_body()
            if not turn_has_content(turn):
                await send_frame({"type": "error", "message": "empty message"})
                await send_frame({"type": "done"})
                continue
            turn_payload = frame.model_dump(exclude_none=True)
            turn_payload.pop("type", None)
            try:
                await mgr.relay_user_turn(
                    connection_id=ref.connection_id,
                    owner_user_id=user.id,
                    remote_agent_id=ref.remote_agent_id,
                    turn_payload=turn_payload,
                    on_frame=send_frame,
                )
            except OctopError as exc:
                await send_frame({"type": "error", "message": str(exc)})
                await send_frame({"type": "done"})
            except Exception:
                logger.exception("bridge chat relay failed")
                await send_frame({"type": "error", "message": "bridge turn failed"})
                await send_frame({"type": "done"})

    try:
        await _relay_while_authorized(websocket, check, relay)
    except WebSocketDisconnect:
        pass
    finally:
        if websocket.application_state == WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await websocket.close()
