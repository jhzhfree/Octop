"""Project allowlisted Jira acceptance results from the audit log."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, cast, get_args

from octop.infra.db.repos.audit import AuditRepo, AuditRow

from .jira import (
    JiraDiagnostic,
    JiraIssueProbeStatus,
    JiraProbeStatus,
    JiraProjectProbeStatus,
    JiraToolPermissions,
    JiraToolStatus,
    valid_gateway_request_id,
)
from .jira_config import valid_jira_client_id

CONNECTION_PROBE_ACTION = "jira.binding.test"
ISSUE_PROBE_ACTION = "jira.binding.test_issue"
PROJECT_PROBE_ACTION = "jira.binding.test_project"

JiraProbeKind = Literal["connection", "issue", "project"]
JiraHistoryStatus = (
    JiraProbeStatus | JiraIssueProbeStatus | JiraProjectProbeStatus | Literal["unknown"]
)
_ACTIONS: dict[str, JiraProbeKind] = {
    CONNECTION_PROBE_ACTION: "connection",
    ISSUE_PROBE_ACTION: "issue",
    PROJECT_PROBE_ACTION: "project",
}
_STATUSES = {
    "connection": get_args(JiraProbeStatus),
    "issue": get_args(JiraIssueProbeStatus),
    "project": get_args(JiraProjectProbeStatus),
}
_DIAGNOSTICS = get_args(JiraDiagnostic)
_TOOL_STATUSES = get_args(JiraToolStatus)


@dataclass(frozen=True)
class JiraProbeHistoryEntry:
    id: str
    created_at: int
    actor: str | None
    kind: JiraProbeKind
    status: JiraHistoryStatus
    diagnostic: JiraDiagnostic | None
    gateway_request_id: str | None
    tools: JiraToolPermissions | None = None
    client_id: str | None = None


@dataclass(frozen=True)
class JiraProbeHistory:
    items: list[JiraProbeHistoryEntry]
    next_before: str | None
    current_client_id: str | None = None


def read_jira_probe_history(
    audit: AuditRepo,
    agent_id: str,
    *,
    limit: int,
    before_id: int | None,
    current_client_id: str | None,
) -> JiraProbeHistory:
    rows = audit.for_target(agent_id, tuple(_ACTIONS), limit=limit + 1, before_id=before_id)
    items = [_history_entry(row) for row in rows[:limit]]
    return JiraProbeHistory(items, items[-1].id if len(rows) > limit else None, current_client_id)


def _history_entry(row: AuditRow) -> JiraProbeHistoryEntry:
    kind = _ACTIONS[row.action]
    try:
        data = json.loads(row.payload) if row.payload and len(row.payload) <= 4096 else None
    except (ValueError, RecursionError):
        data = None
    payload = data if isinstance(data, dict) else {}
    status = payload.get("status")
    diagnostic = payload.get("diagnostic")
    request_id = payload.get("gateway_request_id")
    client_id = payload.get("client_id")
    tools = None
    recorded_tools = payload.get("tools")
    if (
        kind == "connection"
        and status in ("ready", "missing_tool")
        and isinstance(recorded_tools, dict)
    ):
        issue = recorded_tools.get("get_jira_issue")
        project = recorded_tools.get("list_jira_issues")
        if issue in _TOOL_STATUSES and project in _TOOL_STATUSES:
            tools = JiraToolPermissions(cast(JiraToolStatus, issue), cast(JiraToolStatus, project))
    return JiraProbeHistoryEntry(
        id=str(row.id),
        created_at=row.ts,
        actor=row.actor,
        kind=kind,
        status=cast(JiraHistoryStatus, status) if status in _STATUSES[kind] else "unknown",
        diagnostic=cast(JiraDiagnostic, diagnostic) if diagnostic in _DIAGNOSTICS else None,
        gateway_request_id=request_id if valid_gateway_request_id(request_id) else None,
        tools=tools,
        client_id=client_id if valid_jira_client_id(client_id) else None,
    )
