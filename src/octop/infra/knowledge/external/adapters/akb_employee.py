"""Discover and search AKB workspaces using the authenticated employee."""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from octop.infra.knowledge.akb_identity import (
    OctopIdentity,
    delegated_identity_enabled,
    issue_assertion,
)
from octop.infra.knowledge.external.http import (
    drop_api_prefix,
    get_json,
    post_json,
    validate_endpoint,
)
from octop.infra.knowledge.external.normalize import extract_items, filter_chunks, normalize_chunks
from octop.infra.knowledge.external.types import (
    MAX_TOP_K,
    ExternalChunk,
    ExternalSearchResult,
    ExternalSourceError,
    ExternalSourceSpec,
    SourceProbeResult,
    SourceWarning,
)

ORIGIN = "akb-employee"
_PREFIX = "/api/v1/external"
_STATUS = {401: "INVALID_CREDENTIALS", 403: "FORBIDDEN", 429: "RATE_LIMITED"}
_REF = re.compile(r"KB_[A-Za-z0-9_-]{1,124}")
_RETRY = {"TRANSPORT_ERROR", "UPSTREAM_ERROR"}


def _endpoint(spec: ExternalSourceSpec) -> str:
    actual = drop_api_prefix(validate_endpoint(spec.endpoint, allow_insecure_http=False), _PREFIX)
    trusted = os.getenv("OCTOP_AKB_EMPLOYEE_ENDPOINT", "").strip()
    if not trusted or actual != drop_api_prefix(
        validate_endpoint(trusted, allow_insecure_http=False), _PREFIX
    ):
        raise ExternalSourceError(
            "FORBIDDEN", "employee AKB endpoint is not approved", origin=ORIGIN
        )
    return actual + _PREFIX + "/employee"


def _headers(spec: ExternalSourceSpec, creds: dict[str, Any]) -> dict[str, str]:
    if not delegated_identity_enabled():
        raise ExternalSourceError("FORBIDDEN", "employee AKB signing is disabled", origin=ORIGIN)
    identity = spec.octop_identity
    key = creds.get("api_key")
    if (
        not isinstance(identity, OctopIdentity)
        or identity.workload_only
        or not isinstance(key, str)
        or not key
    ):
        raise ExternalSourceError("FORBIDDEN", "employee identity is required", origin=ORIGIN)
    try:
        assertion = issue_assertion(identity)
    except ValueError as exc:
        raise ExternalSourceError(
            "INVALID_CREDENTIALS", "employee AKB signing is not configured", origin=ORIGIN
        ) from exc
    return {
        "X-API-Key": key,
        "X-Octop-Identity": assertion,
        "Accept": "application/json",
    }


async def _read(
    spec: ExternalSourceSpec,
    creds: dict[str, Any],
    deadline: float,
    *,
    ref: str = "",
    query: str = "",
    top_k: int = 1,
) -> Any:
    endpoint = _endpoint(spec)
    loop = asyncio.get_running_loop()
    for attempt in range(2):
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise ExternalSourceError("TIMEOUT", "retrieval deadline exceeded", origin=ORIGIN)
        headers = _headers(spec, creds)
        try:
            if ref:
                return await post_json(
                    endpoint + "/retrievals",
                    headers={
                        **headers,
                        "Content-Type": "application/json",
                        "X-Knowledge-Base-Id": ref,
                    },
                    payload={"knowledgeBaseId": ref, "question": query, "topK": top_k},
                    timeout_seconds=remaining,
                    origin=ORIGIN,
                    status_map=_STATUS,
                    retry_transient=False,
                )
            return await get_json(
                endpoint + "/bases",
                headers=headers,
                timeout_seconds=remaining,
                origin=ORIGIN,
                status_map=_STATUS,
                retry_transient=False,
            )
        except ExternalSourceError as exc:
            # A retry needs a new assertion because the upstream may already have consumed this one.
            if attempt or exc.code not in _RETRY or deadline - loop.time() <= 0.1:
                raise
            await asyncio.sleep(0.1)
    raise AssertionError("unreachable")


async def list_refs(
    spec: ExternalSourceSpec, creds: dict[str, Any], *, deadline: float | None = None
) -> list[dict[str, str]]:
    if deadline is None:
        deadline = asyncio.get_running_loop().time() + spec.timeout_seconds
    response = await _read(spec, creds, deadline)
    refs = {}
    for row in extract_items(response, keys=("bases",)):
        if not isinstance(row, dict):
            continue
        code = row.get("knowledgeBaseId")
        if not isinstance(code, str) or not _REF.fullmatch(code):
            continue
        refs[code] = {
            "ref": code,
            "name": str(row.get("name") or "")[:120],
            "description": str(row.get("description") or "")[:500],
        }
    return list(refs.values())


def _keywords(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", text.casefold()))
    for token in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(token[i : i + 2] for i in range(len(token) - 1))
    return words


async def search(
    spec: ExternalSourceSpec, creds: dict[str, Any], query: str, *, top_k: int
) -> ExternalSearchResult:
    deadline = asyncio.get_running_loop().time() + spec.timeout_seconds
    if spec.ref:
        if not _REF.fullmatch(spec.ref):
            raise ExternalSourceError(
                "INVALID_ARGUMENT", "invalid knowledge base ID", origin=ORIGIN
            )
        selected = [spec.ref]
    else:
        catalog = await list_refs(spec, creds, deadline=deadline)
        terms = _keywords(query)
        ranked = sorted(
            catalog,
            key=lambda item: (
                -len(terms & _keywords(item["name"] + " " + item["description"])),
                item["ref"],
            ),
        )
        selected = [item["ref"] for item in ranked[:4]]
    count = max(1, min(top_k, MAX_TOP_K))

    async def retrieve(ref: str) -> list[ExternalChunk]:
        response = await _read(spec, creds, deadline, ref=ref, query=query, top_k=count)
        return normalize_chunks(extract_items(response, keys=("chunks",)), origin=ORIGIN, ref=ref)

    outcomes = await asyncio.gather(*(retrieve(ref) for ref in selected), return_exceptions=True)
    chunks: list[ExternalChunk] = []
    failures: list[ExternalSourceError] = []
    completed = 0
    for outcome in outcomes:
        if isinstance(outcome, ExternalSourceError) and outcome.code != "INVALID_CREDENTIALS":
            failures.append(outcome)
        elif isinstance(outcome, BaseException):
            raise outcome
        else:
            completed += 1
            chunks.extend(outcome)
    if failures and not completed:
        raise failures[0]
    return ExternalSearchResult(
        chunks=filter_chunks(chunks, min_score=spec.min_score, limit=count),
        warnings=[
            SourceWarning(
                ORIGIN, code, "one or more knowledge bases could not be searched", spec.binding_id
            )
            for code in dict.fromkeys(failure.code for failure in failures)
        ],
    )


async def probe(spec: ExternalSourceSpec, creds: dict[str, Any]) -> SourceProbeResult:
    refs = await list_refs(spec, creds)
    return SourceProbeResult(ok=True, message="AKB employee catalog is available", refs=refs)
