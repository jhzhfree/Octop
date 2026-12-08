"""SSO provider and login-state table access."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

try:
    from psycopg import errors as pg_errors
except ImportError:  # pragma: no cover - optional PostgreSQL driver
    pg_errors = None  # type: ignore[assignment]

from octop.infra.db.pool import DatabasePool
from octop.infra.db.repos._base import DbRow, bool_int, insert_returning_id, map_rows, now_ts


def _is_unique_violation(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return "unique" in str(exc).lower()
    return pg_errors is not None and isinstance(exc, pg_errors.UniqueViolation)


def _parse_extra(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _extra_json(extra: dict[str, Any] | None) -> str:
    return json.dumps(extra or {}, ensure_ascii=False)


@dataclass(frozen=True)
class SsoProviderRow:
    id: int
    enabled: int
    display_name: str
    issuer: str
    client_id: str
    client_secret_enc: bytes | None
    scopes: str
    dashboard_origin: str | None
    created_at: int
    updated_at: int
    kind: str = "oidc"
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: DbRow) -> SsoProviderRow:
        secret = row["client_secret_enc"]
        keys = set(row.keys())
        return cls(
            id=int(row["id"]),
            enabled=int(row["enabled"]),
            display_name=str(row["display_name"]),
            issuer=str(row["issuer"]),
            client_id=str(row["client_id"]),
            client_secret_enc=bytes(secret) if secret is not None else None,
            scopes=str(row["scopes"]),
            dashboard_origin=row["dashboard_origin"],
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
            kind=str(row["kind"]) if "kind" in keys and row["kind"] else "oidc",
            extra=_parse_extra(row["extra"] if "extra" in keys else None),
        )


@dataclass(frozen=True)
class SsoLoginStateRow:
    state: str
    provider_id: int
    nonce: str
    code_verifier: str
    redirect_after: str
    login_code: str | None
    user_id: int | None
    expires_at: int
    consumed_at: int | None
    created_at: int

    @classmethod
    def from_row(cls, row: DbRow) -> SsoLoginStateRow:
        return cls(
            state=str(row["state"]),
            provider_id=int(row["provider_id"]),
            nonce=str(row["nonce"]),
            code_verifier=str(row["code_verifier"]),
            redirect_after=str(row["redirect_after"]),
            login_code=row["login_code"],
            user_id=int(row["user_id"]) if row["user_id"] is not None else None,
            expires_at=int(row["expires_at"]),
            consumed_at=int(row["consumed_at"]) if row["consumed_at"] is not None else None,
            created_at=int(row["created_at"]),
        )


@dataclass(frozen=True)
class WecomDirectoryMember:
    enabled: bool
    display_name: str = ""
    department_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class WecomDirectoryDepartment:
    id: int
    parent_id: int
    name: str


class SsoRepo:
    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def get_provider(self) -> SsoProviderRow | None:
        """Return the OIDC provider row (legacy single-provider helper)."""
        return self.get_by_kind("oidc")

    def get_by_id(self, provider_id: int) -> SsoProviderRow | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM sso_providers WHERE id = ?", (provider_id,)
            ).fetchone()
        return SsoProviderRow.from_row(row) if row else None

    def get_by_kind(self, kind: str) -> SsoProviderRow | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM sso_providers WHERE kind = ?", (kind,)).fetchone()
        return SsoProviderRow.from_row(row) if row else None

    def list(self) -> list[SsoProviderRow]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM sso_providers ORDER BY id").fetchall()
        return map_rows(rows, SsoProviderRow)

    def upsert_provider(
        self,
        *,
        enabled: bool,
        display_name: str,
        issuer: str,
        client_id: str,
        client_secret_enc: bytes | None,
        scopes: str,
        dashboard_origin: str | None,
    ) -> SsoProviderRow:
        return self.upsert_by_kind(
            "oidc",
            enabled=enabled,
            display_name=display_name,
            issuer=issuer,
            client_id=client_id,
            client_secret_enc=client_secret_enc,
            scopes=scopes,
            dashboard_origin=dashboard_origin,
        )

    def upsert_by_kind(
        self,
        kind: str,
        *,
        enabled: bool,
        display_name: str,
        issuer: str,
        client_id: str,
        client_secret_enc: bytes | None,
        scopes: str,
        dashboard_origin: str | None,
        extra: dict[str, Any] | None = None,
        directory_secret_enc: bytes | None = None,
    ) -> SsoProviderRow:
        ts = now_ts()
        extra_json = _extra_json(extra)
        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM sso_providers WHERE kind = ?", (kind,)
            ).fetchone()
            if existing is None:
                try:
                    provider_id = insert_returning_id(
                        conn,
                        "INSERT INTO sso_providers("
                        "enabled, display_name, issuer, client_id, client_secret_enc, scopes, "
                        "dashboard_origin, kind, extra, created_at, updated_at"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            bool_int(enabled),
                            display_name,
                            issuer,
                            client_id,
                            client_secret_enc,
                            scopes,
                            dashboard_origin,
                            kind,
                            extra_json,
                            ts,
                            ts,
                        ),
                    )
                except Exception as exc:
                    if not _is_unique_violation(exc):
                        raise
                    existing = conn.execute(
                        "SELECT * FROM sso_providers WHERE kind = ?", (kind,)
                    ).fetchone()
                    if existing is None:
                        raise
                    provider_id = self._update_provider(
                        conn,
                        int(existing["id"]),
                        enabled=enabled,
                        display_name=display_name,
                        issuer=issuer,
                        client_id=client_id,
                        client_secret_enc=client_secret_enc,
                        scopes=scopes,
                        dashboard_origin=dashboard_origin,
                        extra_json=extra_json,
                        ts=ts,
                    )
            else:
                provider_id = self._update_provider(
                    conn,
                    int(existing["id"]),
                    enabled=enabled,
                    display_name=display_name,
                    issuer=issuer,
                    client_id=client_id,
                    client_secret_enc=client_secret_enc,
                    scopes=scopes,
                    dashboard_origin=dashboard_origin,
                    extra_json=extra_json,
                    ts=ts,
                )
            if directory_secret_enc is not None:
                conn.execute(
                    "INSERT INTO wecom_directory_settings(provider_id, corp_id, secret_enc) "
                    "VALUES (?, ?, ?) ON CONFLICT(provider_id) DO UPDATE SET "
                    "corp_id=excluded.corp_id, secret_enc=excluded.secret_enc",
                    (provider_id, client_id, directory_secret_enc),
                )
            row = conn.execute(
                "SELECT * FROM sso_providers WHERE id = ?", (provider_id,)
            ).fetchone()
        if row is None:
            raise RuntimeError("SSO provider upsert returned no row")
        return SsoProviderRow.from_row(row)

    @staticmethod
    def _update_provider(
        conn: Any,
        provider_id: int,
        *,
        enabled: bool,
        display_name: str,
        issuer: str,
        client_id: str,
        client_secret_enc: bytes | None,
        scopes: str,
        dashboard_origin: str | None,
        extra_json: str,
        ts: int,
    ) -> int:
        fields = [
            "enabled = ?",
            "display_name = ?",
            "issuer = ?",
            "client_id = ?",
            "scopes = ?",
            "dashboard_origin = ?",
            "extra = ?",
            "updated_at = ?",
        ]
        params: list[object] = [
            bool_int(enabled),
            display_name,
            issuer,
            client_id,
            scopes,
            dashboard_origin,
            extra_json,
            ts,
        ]
        if client_secret_enc is not None:
            fields.insert(4, "client_secret_enc = ?")
            params.insert(4, client_secret_enc)
        updated = conn.execute(
            f"UPDATE sso_providers SET {', '.join(fields)} WHERE id = ? "
            "AND (kind <> 'oidc' OR issuer = ? OR NOT EXISTS "
            "(SELECT 1 FROM user_sso_identities WHERE provider_id = ?))",
            (*params, provider_id, issuer, provider_id),
        )
        if updated.rowcount != 1:
            raise ValueError("Remove existing OIDC account bindings before changing the issuer")
        return provider_id

    def has_bound_identities(self, provider_id: int) -> bool:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM user_sso_identities WHERE provider_id=? LIMIT 1", (provider_id,)
            ).fetchone()
        return row is not None

    def wecom_directory_secret(self, provider: SsoProviderRow) -> bytes | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT secret_enc FROM wecom_directory_settings WHERE provider_id=? AND corp_id=?",
                (provider.id, provider.client_id),
            ).fetchone()
        return bytes(row["secret_enc"]) if row else None

    def wecom_directory_status(self) -> dict[str, Any]:
        provider = self.get_by_kind("wecom")
        if provider is None:
            return {
                "required": False,
                "scheduled": False,
                "synced_at": None,
                "member_count": 0,
                "department_count": 0,
            }
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT completed_at, (SELECT COUNT(*) FROM wecom_directory_members m "
                "WHERE m.provider_id=s.provider_id) AS member_count, "
                "(SELECT COUNT(*) FROM wecom_directory_departments d "
                "WHERE d.provider_id=s.provider_id) AS department_count "
                "FROM wecom_directory_snapshots s WHERE provider_id=? AND corp_id=?",
                (provider.id, provider.client_id),
            ).fetchone()
        return {
            "required": provider.extra.get("directory_required") is True,
            "scheduled": provider.extra.get("directory_sync_enabled") is True
            or provider.extra.get("directory_required") is True,
            "synced_at": int(row["completed_at"]) if row else None,
            "member_count": int(row["member_count"]) if row else 0,
            "department_count": int(row["department_count"]) if row else 0,
        }

    def wecom_directory_entries(self, *, limit: int, offset: int) -> dict[str, Any]:
        provider = self.get_by_kind("wecom")
        if provider is None:
            return {"members": [], "departments": [], "has_more": False}
        # Keep related records on one snapshot even if a sync commits between reads.
        with self._db.transaction() as conn:
            if self._db.dialect == "postgresql":
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            rows = conn.execute(
                "SELECT m.subject, m.display_name, m.enabled, m.department_ids_json, i.user_id "
                "FROM wecom_directory_members m "
                "JOIN wecom_directory_snapshots s ON s.provider_id=m.provider_id "
                "LEFT JOIN user_sso_identities i ON i.provider_id=m.provider_id AND i.subject=m.subject "
                "WHERE s.provider_id=? AND s.corp_id=? ORDER BY m.subject LIMIT ? OFFSET ?",
                (provider.id, provider.client_id, limit + 1, offset),
            ).fetchall()
            departments = conn.execute(
                "SELECT d.department_id AS id, d.parent_id, d.name FROM wecom_directory_departments d "
                "JOIN wecom_directory_snapshots s ON s.provider_id=d.provider_id "
                "WHERE s.provider_id=? AND s.corp_id=? ORDER BY d.parent_id, d.department_id",
                (provider.id, provider.client_id),
            ).fetchall()
        return {
            "members": [
                {
                    "subject": row["subject"],
                    "display_name": row["display_name"],
                    "enabled": bool(row["enabled"]),
                    "department_ids": json.loads(row["department_ids_json"]),
                    "user_id": row["user_id"],
                }
                for row in rows[:limit]
            ],
            "departments": [dict(row) for row in departments],
            "has_more": len(rows) > limit,
        }

    def publish_wecom_directory(
        self,
        provider: SsoProviderRow,
        started_at: int,
        members: dict[str, WecomDirectoryMember],
        departments: Sequence[WecomDirectoryDepartment],
        *,
        expected_secret: bytes | None = None,
    ) -> dict[str, Any]:
        now = now_ts()
        with self._db.transaction() as conn:
            # Lock the provider row before checking what credential is current.
            locked = conn.execute(
                "UPDATE sso_providers SET updated_at=updated_at WHERE id=? AND client_id=?",
                (provider.id, provider.client_id),
            )
            setting = conn.execute(
                "SELECT secret_enc FROM wecom_directory_settings WHERE provider_id=? AND corp_id=?",
                (provider.id, provider.client_id),
            ).fetchone()
            stored = bytes(setting["secret_enc"]) if setting else None
            if locked.rowcount != 1 or stored != expected_secret:
                raise ValueError("WeCom directory configuration changed during sync")
            saved = conn.execute(
                "INSERT INTO wecom_directory_snapshots(provider_id, corp_id, started_at, completed_at) "
                "SELECT id, client_id, ?, ? FROM sso_providers WHERE id=? AND client_id=? "
                "ON CONFLICT(provider_id) DO UPDATE SET corp_id=excluded.corp_id, "
                "started_at=excluded.started_at, completed_at=excluded.completed_at "
                "WHERE wecom_directory_snapshots.started_at < excluded.started_at",
                (started_at, now, provider.id, provider.client_id),
            )
            if saved.rowcount != 1:
                raise ValueError("WeCom directory configuration changed or a newer sync completed")
            previous = {
                row["subject"]: (int(row["active_since"]), int(row["active_generation"]))
                for row in conn.execute(
                    "SELECT subject, active_since, active_generation FROM wecom_directory_members "
                    "WHERE provider_id=? AND enabled=1",
                    (provider.id,),
                ).fetchall()
            }
            conn.execute("DELETE FROM wecom_directory_members WHERE provider_id=?", (provider.id,))
            conn.execute(
                "DELETE FROM wecom_directory_departments WHERE provider_id=?", (provider.id,)
            )
            for department in departments:
                conn.execute(
                    "INSERT INTO wecom_directory_departments(provider_id, department_id, parent_id, name) "
                    "VALUES (?, ?, ?, ?)",
                    (provider.id, department.id, department.parent_id, department.name),
                )
            for subject, member in members.items():
                active_since, generation = previous.get(subject, (now, started_at))
                conn.execute(
                    "INSERT INTO wecom_directory_members"
                    "(provider_id, subject, enabled, active_since, active_generation, display_name, department_ids_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        provider.id,
                        subject,
                        int(member.enabled),
                        active_since,
                        generation or started_at,
                        member.display_name,
                        json.dumps(member.department_ids),
                    ),
                )
        return self.wecom_directory_status()

    def wecom_member_allowed(
        self,
        provider: SsoProviderRow,
        subject: str,
        session_started: int | None = None,
    ) -> bool:
        if provider.extra.get("directory_required") is not True:
            return True
        row = self._active_wecom_member(provider, subject)
        return row is not None and (session_started is None or session_started >= row[0])

    def _active_wecom_member(
        self, provider: SsoProviderRow, subject: str
    ) -> tuple[int, int] | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT m.active_since, m.active_generation FROM wecom_directory_snapshots s "
                "JOIN wecom_directory_members m ON m.provider_id=s.provider_id "
                "WHERE s.provider_id=? AND s.corp_id=? AND s.completed_at>=? "
                "AND m.subject=? AND m.enabled=1",
                (provider.id, provider.client_id, now_ts() - 3600, subject),
            ).fetchone()
        return (
            (int(row["active_since"]), int(row["active_generation"])) if row is not None else None
        )

    def _wecom_subject(self, provider: SsoProviderRow, user_id: int) -> str | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT subject FROM user_sso_identities WHERE provider_id=? AND user_id=?",
                (provider.id, user_id),
            ).fetchone()
        return str(row["subject"]) if row is not None else None

    def wecom_user_allowed(self, user_id: int, session_started: int | None = None) -> bool:
        provider = self.get_by_kind("wecom")
        if provider is None or provider.extra.get("directory_required") is not True:
            return True
        subject = self._wecom_subject(provider, user_id)
        return subject is None or self.wecom_member_allowed(provider, subject, session_started)

    def wecom_workload_membership(self, user_id: int) -> tuple[str | None, bool]:
        """Return the current generation and whether the directory confirms removal."""
        provider = self.get_by_kind("wecom")
        if provider is None or provider.extra.get("directory_required") is not True:
            return "local", False
        subject = self._wecom_subject(provider, user_id)
        if subject is None:
            return "local", False
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT m.enabled, m.active_generation FROM wecom_directory_snapshots s "
                "LEFT JOIN wecom_directory_members m ON m.provider_id=s.provider_id AND m.subject=? "
                "WHERE s.provider_id=? AND s.corp_id=? AND s.completed_at>=?",
                (subject, provider.id, provider.client_id, now_ts() - 3600),
            ).fetchone()
        if row is None:
            return None, False
        if not row["enabled"]:
            return None, True
        generation = int(row["active_generation"])
        return (str(generation) if generation > 0 else None), False

    def create_login_state(
        self,
        *,
        state: str,
        provider_id: int,
        nonce: str,
        code_verifier: str,
        redirect_after: str,
        expires_at: int,
        user_id: int | None = None,
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO sso_login_states("
                "state, provider_id, nonce, code_verifier, redirect_after, user_id, "
                "expires_at, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    state,
                    provider_id,
                    nonce,
                    code_verifier,
                    redirect_after,
                    user_id,
                    expires_at,
                    now_ts(),
                ),
            )

    def take_login_state(self, state: str) -> SsoLoginStateRow | None:
        """Atomically claim a login state for one callback attempt."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "UPDATE sso_login_states SET consumed_at = ? "
                "WHERE state = ? AND consumed_at IS NULL AND expires_at > ? "
                "AND login_code IS NULL RETURNING *",
                (now_ts(), state, now_ts()),
            ).fetchone()
        return SsoLoginStateRow.from_row(row) if row else None

    def attach_login_code(self, state: str, login_code: str, user_id: int, expires_at: int) -> None:
        """Attach a one-time login code after a claimed callback succeeds.

        Clears ``consumed_at`` so ``consume_login_code`` can finalize the session.
        """
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sso_login_states SET login_code = ?, user_id = ?, expires_at = ?, "
                "consumed_at = NULL WHERE state = ? AND login_code IS NULL",
                (login_code, user_id, expires_at, state),
            )

    def consume_login_code(
        self, login_code: str, *, provider_id: int | None = None
    ) -> dict[str, int] | None:
        provider_filter = " AND provider_id = ?" if provider_id is not None else ""
        params: tuple[int | str, ...] = (now_ts(), login_code, now_ts())
        if provider_id is not None:
            params = (*params, provider_id)
        with self._db.transaction() as conn:
            row = conn.execute(
                "UPDATE sso_login_states SET consumed_at = ? "
                "WHERE login_code = ? AND consumed_at IS NULL AND expires_at > ? "
                f"AND user_id IS NOT NULL{provider_filter} RETURNING user_id",
                params,
            ).fetchone()
        return {"user_id": int(row["user_id"])} if row else None

    def delete_expired(self, now: int | None = None) -> None:
        ts = now if now is not None else now_ts()
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sso_login_states WHERE expires_at <= ?", (ts,))
