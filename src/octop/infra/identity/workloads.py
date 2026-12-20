"""Independent workload credentials, backed by a dedicated SQLite database."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from .dpop import is_eac_oa_endpoint, thumbprint, token_proof_id

ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
TOKEN_SECONDS = 300
ASSERTION_SECONDS = 60
ENROLLMENT_SECONDS = 600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workloads (
    client_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    audience TEXT NOT NULL,
    approved_by INTEGER NOT NULL,
    approved_at INTEGER NOT NULL,
    ticket_hash TEXT,
    public_key BLOB,
    activated_at INTEGER,
    revoked_at INTEGER
);
CREATE TABLE IF NOT EXISTS used_assertions (
    client_id TEXT NOT NULL,
    jti TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (client_id, jti)
);
CREATE INDEX IF NOT EXISTS ix_used_assertions_expiry ON used_assertions(expires_at);
"""


class CredentialRejected(Exception):
    """The supplied credential or requested audience could not be accepted."""


@dataclass(frozen=True)
class WorkloadPolicy:
    owner_id: int
    generation: str


def _https_url(value: str) -> bool:
    url = urlsplit(value)
    return bool(
        url.scheme == "https"
        and url.hostname
        and url.username is None
        and not url.query
        and not url.fragment
        and not any(character.isspace() for character in value)
    )


class WorkloadIdentity:
    def __init__(self, database: Path, issuer: str, signing_key: rsa.RSAPrivateKey) -> None:
        if not _https_url(issuer) or not issuer.endswith("/identity"):
            raise ValueError("Workload identity issuer must be an HTTPS URL ending in /identity")
        if signing_key.key_size < 2048:
            raise ValueError("Workload identity signing key must be at least 2048 bits")
        self.issuer = issuer
        self._database = database
        self._signing_key = signing_key
        self._public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
        thumbprint = json.dumps(self._public_jwk, separators=(",", ":"), sort_keys=True)
        self._public_jwk.update(
            kid=hashlib.sha256(thumbprint.encode()).hexdigest(), alg="RS256", use="sig"
        )
        with self._connection() as conn:
            conn.executescript(_SCHEMA)

    @classmethod
    def from_environment(cls) -> WorkloadIdentity | None:
        issuer = os.environ.get("OCTOP_WORKLOAD_ISSUER")
        database = os.environ.get("OCTOP_WORKLOAD_DB")
        key_file = os.environ.get("OCTOP_WORKLOAD_SIGNING_KEY_FILE")
        if not any((issuer, database, key_file)):
            return None
        if not issuer or not database or not key_file:
            raise ValueError(
                "Configure workload identity issuer, database and signing key together"
            )
        key = serialization.load_pem_private_key(Path(key_file).read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("Workload identity requires an RSA signing key")
        return cls(Path(database), issuer, key)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._database, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn

    @property
    def token_endpoint(self) -> str:
        return self.issuer + "/v1/token"

    def jwks(self) -> dict[str, list[dict[str, Any]]]:
        return {"keys": [dict(self._public_jwk)]}

    def approve(self, agent_id: str, audience: str, approved_by: int, now: int) -> dict[str, Any]:
        if not _https_url(audience):
            raise ValueError("A single HTTPS resource audience is required")
        client_id = f"octop-{uuid.uuid4()}"
        ticket = secrets.token_urlsafe(32)
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO workloads (client_id, agent_id, audience, approved_by, approved_at,"
                " ticket_hash) VALUES (?, ?, ?, ?, ?, ?)",
                (client_id, agent_id, audience, approved_by, now, self._ticket_hash(ticket)),
            )
        return {
            "client_id": client_id,
            "ticket": ticket,
            "expires_in": ENROLLMENT_SECONDS,
            "enrollment_endpoint": self.issuer + "/v1/agent-enrollments",
            "token_endpoint": self.token_endpoint,
        }

    def enroll(
        self,
        client_id: str,
        ticket: str,
        public_key: str,
        assertion: str,
        now: int,
        agent_enabled: Callable[[str], bool],
    ) -> None:
        key = self._load_client_key(public_key.encode())
        claims = self._verify_assertion(
            key, assertion, client_id, self.issuer + "/v1/agent-enrollments", now
        )
        digest = self._ticket_hash(ticket)
        if not hmac.compare_digest(str(claims.get("ticket_hash", "")).encode(), digest.encode()):
            raise CredentialRejected
        with self._transaction() as conn:
            row = self._active_row(conn, client_id)
            if (
                not row["ticket_hash"]
                or row["approved_at"] + ENROLLMENT_SECONDS <= now
                or not hmac.compare_digest(row["ticket_hash"], digest)
                or not agent_enabled(row["agent_id"])
            ):
                raise CredentialRejected
            conn.execute(
                "UPDATE workloads SET ticket_hash = NULL, public_key = ?, activated_at = ?"
                " WHERE client_id = ?",
                (
                    key.public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                    ),
                    now,
                    client_id,
                ),
            )

    def register_managed(
        self, agent_id: str, audience: str, approved_by: int, now: int, key: rsa.RSAPublicKey
    ) -> str:
        if not _https_url(audience) or not 2048 <= key.key_size <= 4096:
            raise ValueError("Invalid managed workload")
        client_id = f"octop-{uuid.uuid4()}"
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO workloads (client_id, agent_id, audience, approved_by, approved_at,"
                " public_key, activated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    client_id,
                    agent_id,
                    audience,
                    approved_by,
                    now,
                    key.public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                    ),
                    now,
                ),
            )
        return client_id

    def exchange(
        self,
        client_id: str,
        assertion: str,
        now: int,
        agent_policy: Callable[[str], WorkloadPolicy | None],
        proof: str | None = None,
    ) -> dict[str, str | int]:
        with self._transaction() as conn:
            row = self._active_row(conn, client_id)
            if row["public_key"] is None:
                raise CredentialRejected
            key = self._load_client_key(row["public_key"])
            claims = self._verify_assertion(key, assertion, client_id, self.token_endpoint, now)
            policy = agent_policy(row["agent_id"])
            expected_owner = claims.get("employee_id")
            if (
                policy is None
                or (
                    "employee_id" in claims
                    and (type(expected_owner) is not int or expected_owner != policy.owner_id)
                )
                or ("agent_id" in claims and claims["agent_id"] != row["agent_id"])
                or ("resource" in claims and claims["resource"] != row["audience"])
            ):
                raise CredentialRejected
            bound_employee = (
                expected_owner is not None and "agent_id" in claims and "resource" in claims
            )
            oa = is_eac_oa_endpoint(row["audience"])
            if oa != (proof is not None) or oa and not bound_employee:
                raise CredentialRejected
            assertions = [(client_id, claims["jti"], claims["exp"])]
            if proof is not None:
                try:
                    proof_id = token_proof_id(proof, key, self.token_endpoint, now)
                except ValueError as exc:
                    raise CredentialRejected from exc
                assertions.append((client_id, "dpop:" + proof_id, now + 120))
            conn.execute("DELETE FROM used_assertions WHERE expires_at <= ?", (now,))
            inserted = conn.executemany(
                "INSERT OR IGNORE INTO used_assertions VALUES (?, ?, ?)",
                assertions,
            )
            if inserted.rowcount != len(assertions):
                raise CredentialRejected
            token = jwt.encode(
                {
                    "iss": self.issuer,
                    "sub": client_id,
                    "client_id": client_id,
                    "aud": row["audience"],
                    "scope": "mcp:access",
                    "iat": now,
                    "exp": now + TOKEN_SECONDS,
                    "jti": str(uuid.uuid4()),
                    "subject_type": "workload",
                    "agent_id": row["agent_id"],
                    **({"employee_id": policy.owner_id} if bound_employee else {}),
                    **({"cnf": {"jkt": thumbprint(key)}} if oa else {}),
                    "credential_ref": client_id,
                    "workload_generation": policy.generation,
                },
                self._signing_key,
                algorithm="RS256",
                headers={"typ": "at+jwt", "kid": self._public_jwk["kid"]},
            )
        return {
            "access_token": token,
            "token_type": "DPoP" if oa else "Bearer",
            "expires_in": TOKEN_SECONDS,
        }

    def revoke(self, client_id: str, now: int) -> bool:
        with self._connection() as conn:
            return (
                conn.execute(
                    "UPDATE workloads SET revoked_at = COALESCE(revoked_at, ?), ticket_hash = NULL"
                    " WHERE client_id = ?",
                    (now, client_id),
                ).rowcount
                == 1
            )

    def status(self, client_id: str, now: int) -> dict[str, Any] | None:
        return self.statuses((client_id,), now).get(client_id)

    def statuses(self, client_ids: Iterable[str], now: int) -> dict[str, dict[str, Any]]:
        statuses = {}
        with self._connection() as conn:
            for client_id in client_ids:
                row = conn.execute(
                    "SELECT client_id, agent_id, audience, approved_by, approved_at,"
                    " activated_at, revoked_at FROM workloads WHERE client_id = ?",
                    (client_id,),
                ).fetchone()
                if row is not None:
                    statuses[client_id] = self._status(row, now)
        return statuses

    def list(self, now: int, *, offset: int, limit: int) -> list[dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT client_id, agent_id, audience, approved_by, approved_at,"
                " activated_at, revoked_at FROM workloads"
                " ORDER BY approved_at DESC, client_id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [self._status(row, now) for row in rows]

    @staticmethod
    def _status(row: sqlite3.Row, now: int) -> dict[str, Any]:
        info = dict(row)
        if row["revoked_at"] is not None:
            info["status"] = "revoked"
        elif row["activated_at"] is not None:
            info["status"] = "active"
        elif row["approved_at"] + ENROLLMENT_SECONDS <= now:
            info["status"] = "expired"
        else:
            info["status"] = "pending"
        return info

    @staticmethod
    def _active_row(conn: sqlite3.Connection, client_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM workloads WHERE client_id = ? AND revoked_at IS NULL",
            (client_id,),
        ).fetchone()
        if not isinstance(row, sqlite3.Row):
            raise CredentialRejected
        return row

    @staticmethod
    def _ticket_hash(ticket: str) -> str:
        return hashlib.sha256(ticket.encode()).hexdigest()

    @staticmethod
    def _load_client_key(encoded: bytes) -> rsa.RSAPublicKey:
        try:
            key = serialization.load_pem_public_key(encoded)
        except ValueError as exc:
            raise CredentialRejected from exc
        if not isinstance(key, rsa.RSAPublicKey) or not 2048 <= key.key_size <= 4096:
            raise CredentialRejected
        return key

    @staticmethod
    def _verify_assertion(
        key: rsa.RSAPublicKey,
        assertion: str,
        client_id: str,
        audience: str,
        now: int,
    ) -> dict[str, Any]:
        try:
            claims = jwt.decode(
                assertion,
                key,
                algorithms=["RS256"],
                audience=audience,
                issuer=client_id,
                options={
                    "require": ["exp", "iat", "iss", "sub", "aud", "jti"],
                    "strict_aud": True,
                    "verify_exp": False,
                    "verify_iat": False,
                    "verify_nbf": False,
                },
            )
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError) as exc:
            raise CredentialRejected from exc
        issued, expiry, jti = claims["iat"], claims["exp"], claims["jti"]
        not_before = claims.get("nbf", issued)
        if (
            claims["sub"] != client_id
            or type(issued) is not int
            or type(expiry) is not int
            or type(not_before) is not int
            or not_before > now
            or not (now - ASSERTION_SECONDS <= issued <= now + 5)
            or not (max(now, issued) < expiry <= issued + ASSERTION_SECONDS)
            or not isinstance(jti, str)
            or not 1 <= len(jti) <= 128
        ):
            raise CredentialRejected
        return claims
