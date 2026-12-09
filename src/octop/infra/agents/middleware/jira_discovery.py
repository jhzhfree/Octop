"""Filter Jira model and tool requests using the current employee's discovery."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from octop.infra.enterprise_assistant.jira import (
    JIRA_TOOL_NAMES,
    discover_jira_read_tools,
    jira_binding_client_id,
    jira_employee_for_call,
)

if TYPE_CHECKING:
    from octop.infra.db.services import RepoBundle

_DISCOVERY_TIMEOUT_SECONDS = 5


@dataclass
class _TurnDiscovery:
    tools: dict[tuple[str, int, str], frozenset[str]] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_turn_discovery: ContextVar[_TurnDiscovery | None] = ContextVar("jira_discovery", default=None)


@contextmanager
def jira_discovery_scope() -> Iterator[None]:
    """Keep discovered Jira tools in the current invocation, outside checkpoint state."""
    token = _turn_discovery.set(_TurnDiscovery())
    try:
        yield
    finally:
        _turn_discovery.reset(token)


def _tool_name(tool: Any) -> str:
    name = tool.get("name") if isinstance(tool, Mapping) else getattr(tool, "name", None)
    return name if isinstance(name, str) else ""


def _filtered(request: ModelRequest[Any], allowed: frozenset[str]) -> ModelRequest[Any]:
    tools = [
        tool
        for tool in request.tools
        if (name := _tool_name(tool)) not in JIRA_TOOL_NAMES or name in allowed
    ]
    return request.override(tools=tools) if len(tools) != len(request.tools) else request


def _denied(request: ToolCallRequest) -> ToolMessage:
    return ToolMessage(
        content='{"error":"JIRA_ACCESS_DENIED"}',
        tool_call_id=str(request.tool_call.get("id") or ""),
        status="error",
    )


class JiraToolDiscoveryMiddleware(AgentMiddleware[Any, Any]):
    def __init__(self, repos: RepoBundle, agent_id: str) -> None:
        self._repos = repos
        self._agent_id = agent_id

    async def _discover(self, employee_id: int, client_id: str) -> frozenset[str]:
        try:
            async with asyncio.timeout(_DISCOVERY_TIMEOUT_SECONDS):
                return await discover_jira_read_tools(
                    self._repos, self._agent_id, employee_id, client_id
                )
        except TimeoutError:
            return frozenset()

    async def _visible(self) -> frozenset[str]:
        employee_id = jira_employee_for_call(self._repos, self._agent_id)
        if employee_id is None:
            return frozenset()
        client_id = jira_binding_client_id(self._repos, self._agent_id)
        if client_id is None:
            return frozenset()
        turn = _turn_discovery.get()
        if turn is None:
            return await self._discover(employee_id, client_id)
        key = (self._agent_id, employee_id, client_id)
        async with turn.lock:
            if key not in turn.tools:
                turn.tools[key] = await self._discover(employee_id, client_id)
            return turn.tools[key]

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        return handler(_filtered(request, frozenset()))

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        if not any(_tool_name(tool) in JIRA_TOOL_NAMES for tool in request.tools):
            return await handler(request)
        return await handler(_filtered(request, await self._visible()))

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        return (
            _denied(request) if request.tool_call["name"] in JIRA_TOOL_NAMES else handler(request)
        )

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        name = request.tool_call["name"]
        if name in JIRA_TOOL_NAMES and name not in await self._visible():
            return _denied(request)
        return await handler(request)
