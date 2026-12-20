"""Managed Jira configuration, with the deployment registry as the default."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeGuard, cast
from urllib.parse import urlsplit

from octop.infra.auth.sso.crypto import decrypt_secret
from octop.infra.db.services import RepoBundle
from octop.infra.identity.workloads import WorkloadIdentity
from octop.infra.knowledge.external.http import validate_endpoint
from octop.infra.knowledge.external.types import ExternalSourceError

from .expert_gateway import (
    ExpertBinding,
    ExpertGatewaySettings,
    GatewayConfigConflict,
    bind_expert,
    remove_expert_binding,
    save_gateway_endpoint,
)
from .expert_gateway import private_expert as private_expert

_SETTINGS = "enterprise_jira.v1"
_CLIENT = re.compile(r"octop-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_MAX_FILE = 65536
JiraConfigConflict = GatewayConfigConflict
JiraRegistrationState = Literal[
    "active", "pending", "expired", "revoked", "missing", "scope_mismatch", "unavailable"
]


@dataclass(frozen=True)
class JiraProfile:
    client_id: str
    endpoint: str
    key_file: str = ""
    private_key: bytes | None = field(default=None, repr=False)


def jira_endpoint(value: str) -> str:
    endpoint = validate_endpoint(value)
    parsed = urlsplit(endpoint)
    if (
        not (parsed.path.endswith("/modern") or is_eac_jira_endpoint(endpoint))
        or "." in parsed.path.split("/")
        or ".." in parsed.path.split("/")
        or "%" in parsed.path
        or any(c.isspace() or c in "\\?#" for c in endpoint)
    ):
        raise ValueError("Use the complete HTTPS Jira MCP endpoint")
    return endpoint


def is_eac_jira_endpoint(endpoint: str) -> bool:
    return urlsplit(endpoint).path == "/mcp/jira"


def jira_registration_state(
    registration: dict[str, Any] | None, agent_id: str, endpoint: str
) -> JiraRegistrationState:
    if registration is None:
        return "missing"
    try:
        audience = validate_endpoint(endpoint)
    except (ExternalSourceError, ValueError):
        return "scope_mismatch"
    if registration["agent_id"] != agent_id or registration["audience"] != audience:
        return "scope_mismatch"
    status = registration["status"]
    if status in ("active", "pending", "expired", "revoked"):
        return cast(JiraRegistrationState, status)
    return "unavailable"


def read_jira_settings(repos: RepoBundle) -> ExpertGatewaySettings:
    return ExpertGatewaySettings.load(repos.settings_repo.get(_SETTINGS))


def valid_jira_client_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _CLIENT.fullmatch(value) is not None


def save_jira_endpoint(repos: RepoBundle, endpoint: str) -> None:
    save_gateway_endpoint(repos, _SETTINGS, jira_endpoint(endpoint))


def bind_jira_expert(
    repos: RepoBundle,
    identity: WorkloadIdentity,
    agent_id: str,
    admin_id: int,
    expected_client: str | None,
) -> ExpertBinding:
    return bind_expert(repos, _SETTINGS, identity, agent_id, admin_id, expected_client)


def remove_jira_binding(
    repos: RepoBundle, identity: WorkloadIdentity, agent_id: str, expected_client: str
) -> None:
    remove_expert_binding(repos, _SETTINGS, identity, agent_id, expected_client)


def legacy_jira() -> tuple[str | None, dict[str, tuple[str, str]]]:
    endpoint, filename = (
        os.getenv("OCTOP_JIRA_MCP_ENDPOINT"),
        os.getenv("OCTOP_JIRA_ENROLLMENTS_FILE"),
    )
    if not endpoint or not filename:
        return None, {}
    with Path(filename).open("rb") as stream:
        raw = stream.read(_MAX_FILE + 1)
    if len(raw) > _MAX_FILE:
        raise ValueError("Jira enrollment configuration is too large")
    entries = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(entries, dict):
        raise ValueError("Invalid Jira enrollment configuration")
    clients, keys = set(), set()
    profiles = {}
    for expert, enrollment in entries.items():
        if not expert or len(expert) > 128 or not isinstance(enrollment, dict):
            raise ValueError("Invalid Jira expert enrollment")
        client_id, key_file = enrollment.get("client_id"), enrollment.get("key_file")
        if (
            enrollment.keys() != {"client_id", "key_file"}
            or not valid_jira_client_id(client_id)
            or not isinstance(key_file, str)
            or not Path(key_file).is_absolute()
            or client_id in clients
            or key_file in keys
        ):
            raise ValueError("Invalid or shared Jira expert enrollment")
        clients.add(client_id)
        keys.add(key_file)
        profiles[expert] = client_id, key_file
    return endpoint, profiles


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    response = dict(pairs)
    if len(response) != len(pairs):
        raise ValueError("Duplicate Jira enrollment configuration key")
    return response


def jira_profile(
    repos: RepoBundle, agent_id: str, *, include_key: bool = False
) -> JiraProfile | None:
    settings = read_jira_settings(repos)
    if agent_id in settings.bindings:
        binding = settings.active_binding(repos, agent_id)
        if binding is None:
            return None
        key = (
            decrypt_secret(repos.secret_repo, binding.encrypted_key.encode("ascii")).encode("ascii")
            if include_key
            else None
        )
        return JiraProfile(binding.client_id, binding.endpoint, private_key=key)
    endpoint, registry = legacy_jira()
    if endpoint is None or agent_id not in registry:
        return None
    return JiraProfile(registry[agent_id][0], endpoint, registry[agent_id][1])
