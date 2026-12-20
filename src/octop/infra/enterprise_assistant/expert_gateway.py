"""Managed workload bindings for employee-owned experts."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from langgraph.config import get_config

from octop.infra.agents.teams.service import is_team_agent
from octop.infra.auth.sso.crypto import encrypt_secret
from octop.infra.db.repos.agents import AgentRow
from octop.infra.db.services import RepoBundle
from octop.infra.identity.workloads import WorkloadIdentity


class GatewayConfigConflict(Exception):
    """The managed gateway configuration changed during an administrator's edit."""


@dataclass(frozen=True)
class ExpertBinding:
    client_id: str
    endpoint: str
    owner_id: int
    encrypted_key: str = field(repr=False)


@dataclass(frozen=True)
class ExpertGatewaySettings:
    endpoint: str | None = None
    bindings: dict[str, ExpertBinding | None] = field(default_factory=dict)

    @classmethod
    def load(cls, raw: str | None) -> ExpertGatewaySettings:
        if raw is None:
            return cls()
        data = json.loads(raw)
        return cls(
            data["endpoint"],
            {
                agent: ExpertBinding(**entry) if entry else None
                for agent, entry in data["bindings"].items()
            },
        )

    def store(self, repos: RepoBundle, name: str, expected: str | None) -> None:
        if not repos.settings_repo.compare_and_set(name, expected, json.dumps(asdict(self))):
            raise GatewayConfigConflict()

    def active_binding(self, repos: RepoBundle, agent_id: str) -> ExpertBinding | None:
        binding = self.bindings.get(agent_id)
        if binding is None or binding.endpoint != self.endpoint:
            return None
        expert = private_expert(repos, agent_id)
        return binding if expert is not None and expert.user_id == binding.owner_id else None


def private_expert(repos: RepoBundle, agent_id: str) -> AgentRow | None:
    row = repos.agent_repo.get(agent_id)
    if row is None or not row.enabled or row.user_id is None or row.is_shared or is_team_agent(row):
        return None
    owner = repos.user_repo.get(row.user_id)
    return row if owner is not None and not owner.disabled else None


def employee_for_expert_call(repos: RepoBundle, agent_id: str) -> int | None:
    try:
        config = get_config().get("configurable") or {}
    except RuntimeError:
        return None
    user_id = str(config.get("user"))
    if config.get("agent_id") != agent_id or not re.fullmatch(r"[1-9][0-9]{0,18}", user_id):
        return None
    employee_id = int(user_id)
    agent = repos.agent_repo.get(agent_id)
    owner = repos.user_repo.get(employee_id)
    if (
        agent is None
        or not agent.enabled
        or agent.user_id != employee_id
        or owner is None
        or owner.disabled
    ):
        return None
    return employee_id


def save_gateway_endpoint(repos: RepoBundle, name: str, endpoint: str) -> None:
    raw = repos.settings_repo.get(name)
    current = ExpertGatewaySettings.load(raw)
    ExpertGatewaySettings(endpoint, current.bindings).store(repos, name, raw)


def bind_expert(
    repos: RepoBundle,
    name: str,
    identity: WorkloadIdentity,
    agent_id: str,
    admin_id: int,
    expected_client: str | None,
) -> ExpertBinding:
    raw = repos.settings_repo.get(name)
    current = ExpertGatewaySettings.load(raw)
    if current.endpoint is None:
        raise ValueError("Save the MCP service URL first")
    expert = private_expert(repos, agent_id)
    if expert is None or expert.user_id is None:
        raise ValueError("An enabled private employee expert is required")
    previous = current.bindings.get(agent_id)
    if (previous.client_id if previous is not None else None) != expected_client:
        raise GatewayConfigConflict()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")
    encrypted = encrypt_secret(repos.secret_repo, private).decode("ascii")
    now = int(time.time())
    client_id = identity.register_managed(
        agent_id, current.endpoint, admin_id, now, key.public_key()
    )
    binding = ExpertBinding(client_id, current.endpoint, expert.user_id, encrypted)
    try:
        ExpertGatewaySettings(current.endpoint, {**current.bindings, agent_id: binding}).store(
            repos, name, raw
        )
    except Exception:
        identity.revoke(client_id, now)
        raise
    if previous is not None:
        identity.revoke(previous.client_id, now)
    return binding


def remove_expert_binding(
    repos: RepoBundle, name: str, identity: WorkloadIdentity, agent_id: str, expected_client: str
) -> None:
    raw = repos.settings_repo.get(name)
    current = ExpertGatewaySettings.load(raw)
    binding = current.bindings.get(agent_id)
    if binding is None or binding.client_id != expected_client:
        raise GatewayConfigConflict()
    ExpertGatewaySettings(current.endpoint, {**current.bindings, agent_id: None}).store(
        repos, name, raw
    )
    identity.revoke(binding.client_id, int(time.time()))
