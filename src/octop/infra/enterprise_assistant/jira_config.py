"""Managed Jira configuration, with the deployment registry as the default."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeGuard, cast
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from octop.infra.agents.teams.service import is_team_agent
from octop.infra.auth.sso.crypto import decrypt_secret, encrypt_secret
from octop.infra.db.repos.agents import AgentRow
from octop.infra.db.services import RepoBundle
from octop.infra.identity.workloads import WorkloadIdentity
from octop.infra.knowledge.external.http import validate_endpoint
from octop.infra.knowledge.external.types import ExternalSourceError

_SETTINGS = "enterprise_jira.v1"
_CLIENT = re.compile(r"octop-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_MAX_FILE = 65536
JiraRegistrationState = Literal[
    "active", "pending", "expired", "revoked", "missing", "scope_mismatch", "unavailable"
]


class JiraConfigConflict(Exception):
    """The managed Jira configuration changed while an administrator edited it."""


@dataclass(frozen=True)
class JiraBinding:
    client_id: str
    endpoint: str
    owner_id: int
    encrypted_key: str


@dataclass(frozen=True)
class JiraSettings:
    endpoint: str | None = None
    bindings: dict[str, JiraBinding | None] = field(default_factory=dict)

    @classmethod
    def load(cls, raw: str | None) -> JiraSettings:
        if raw is None:
            return cls()
        data = json.loads(raw)
        return cls(
            data["endpoint"],
            {
                agent: JiraBinding(**entry) if entry else None
                for agent, entry in data["bindings"].items()
            },
        )

    def store(self, repos: RepoBundle, expected: str | None) -> None:
        if not repos.settings_repo.compare_and_set(_SETTINGS, expected, json.dumps(asdict(self))):
            raise JiraConfigConflict()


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


def private_expert(repos: RepoBundle, agent_id: str) -> AgentRow | None:
    row = repos.agent_repo.get(agent_id)
    if row is None or not row.enabled or row.user_id is None or row.is_shared or is_team_agent(row):
        return None
    owner = repos.user_repo.get(row.user_id)
    return row if owner is not None and not owner.disabled else None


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


def read_jira_settings(repos: RepoBundle) -> JiraSettings:
    return JiraSettings.load(repos.settings_repo.get(_SETTINGS))


def valid_jira_client_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _CLIENT.fullmatch(value) is not None


def save_jira_endpoint(repos: RepoBundle, endpoint: str) -> None:
    endpoint = jira_endpoint(endpoint)
    raw = repos.settings_repo.get(_SETTINGS)
    current = JiraSettings.load(raw)
    JiraSettings(endpoint, current.bindings).store(repos, raw)


def bind_jira_expert(
    repos: RepoBundle,
    identity: WorkloadIdentity,
    agent_id: str,
    admin_id: int,
    expected_client: str | None,
) -> JiraBinding:
    raw = repos.settings_repo.get(_SETTINGS)
    current = JiraSettings.load(raw)
    if current.endpoint is None:
        raise ValueError("Save the Modern MCP service URL first")
    expert = private_expert(repos, agent_id)
    if expert is None or expert.user_id is None:
        raise ValueError("An enabled private employee expert is required")
    previous = current.bindings.get(agent_id)
    if (previous.client_id if previous is not None else None) != expected_client:
        raise JiraConfigConflict()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")
    encrypted = encrypt_secret(repos.secret_repo, private).decode("ascii")
    now = int(time.time())
    client_id = identity.register_managed(
        agent_id, current.endpoint, admin_id, now, key.public_key()
    )
    binding = JiraBinding(client_id, current.endpoint, expert.user_id, encrypted)
    try:
        JiraSettings(current.endpoint, {**current.bindings, agent_id: binding}).store(repos, raw)
    except Exception:
        identity.revoke(client_id, now)
        raise
    if previous is not None:
        identity.revoke(previous.client_id, now)
    return binding


def remove_jira_binding(
    repos: RepoBundle, identity: WorkloadIdentity, agent_id: str, expected_client: str
) -> None:
    raw = repos.settings_repo.get(_SETTINGS)
    current = JiraSettings.load(raw)
    binding = current.bindings.get(agent_id)
    if binding is None or binding.client_id != expected_client:
        raise JiraConfigConflict()
    JiraSettings(current.endpoint, {**current.bindings, agent_id: None}).store(repos, raw)
    identity.revoke(binding.client_id, int(time.time()))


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
        binding = settings.bindings[agent_id]
        expert = private_expert(repos, agent_id) if binding is not None else None
        if (
            binding is None
            or binding.endpoint != settings.endpoint
            or expert is None
            or expert.user_id != binding.owner_id
        ):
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
