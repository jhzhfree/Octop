"""Immutable request payloads and the latest observed gateway outcome."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from octop.infra.db.pool import DatabasePool

TERMINAL = frozenset({"SUCCEEDED", "REJECTED", "UNKNOWN", "EXPIRED", "RECONCILED", "CONFLICT"})


class ProcurementRequests:
    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def create(self, user_id: int, center: str, destination: str, fields: dict[str, Any]) -> str:
        request_id = str(uuid.uuid4())
        arguments = {
            **fields,
            "asset_id": center,
            "request_key": request_id,
            "requested_by": str(user_id),
            "currency": "CNY",
        }
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO procurement_requests(request_id, owner_id, cost_center, destination, "
                "arguments_json, state, created_at) VALUES (?, ?, ?, ?, ?, 'DRAFT', ?)",
                (request_id, user_id, center, destination, json.dumps(arguments), int(time.time())),
            )
        return request_id

    def get(self, user_id: int, request_id: str) -> dict[str, Any] | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM procurement_requests WHERE owner_id=? AND request_id=?",
                (user_id, request_id),
            ).fetchone()
        return dict(row) if row else None

    def list(self, user_id: int, centers: list[str]) -> list[dict[str, Any]]:
        if not centers:
            return []
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM procurement_requests WHERE owner_id=? AND cost_center IN ("
                + ",".join("?" for _ in centers)
                + ") ORDER BY created_at DESC, request_id DESC LIMIT 100",
                (user_id, *centers),
            ).fetchall()
        return [public_request(dict(row)) for row in rows]

    def observe(
        self,
        user_id: int,
        request_id: str,
        state: str,
        approval_id: str | None,
        receipt: dict[str, str] | None,
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE procurement_requests SET state=?, approval_id=COALESCE(?,approval_id), receipt_json=? "
                "WHERE owner_id=? AND request_id=? "
                "AND (state NOT IN ('SUCCEEDED','REJECTED','UNKNOWN','EXPIRED','RECONCILED','CONFLICT') "
                "OR (?='SUCCEEDED' AND state='UNKNOWN')) "
                "AND NOT (state='EXECUTING' AND ?='PENDING')",
                (
                    state,
                    approval_id,
                    json.dumps(receipt) if receipt else None,
                    user_id,
                    request_id,
                    state,
                    state,
                ),
            )


def public_request(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "request_id": row["request_id"],
        "cost_center": row["cost_center"],
        "arguments": json.loads(row["arguments_json"]),
        "state": row["state"],
        "approval_id": row["approval_id"],
        "created_at": row["created_at"],
        "receipt": json.loads(row["receipt_json"]) if row["receipt_json"] else None,
    }
