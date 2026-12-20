"""TLS and identity fixtures for the live EAC integrations."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def configure_eac_identity(home: Path, monkeypatch: pytest.MonkeyPatch, service: str) -> None:
    identity_key = home / "issuer.pem"
    identity_key.write_bytes(
        rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    status_key = home / "eac-status.key"
    status_key.write_text(os.environ["OCTOP_EAC_TEST_STATUS_SECRET"], encoding="ascii")
    monkeypatch.setenv("OCTOP_WORKLOAD_ISSUER", os.environ["OCTOP_EAC_TEST_ORIGIN"] + "/identity")
    monkeypatch.setenv("OCTOP_WORKLOAD_DB", str(home / "workloads.sqlite3"))
    monkeypatch.setenv("OCTOP_WORKLOAD_SIGNING_KEY_FILE", str(identity_key))
    monkeypatch.setenv("OCTOP_WORKLOAD_STATUS_SECRET_FILE", str(status_key))
    monkeypatch.setenv(f"OCTOP_{service.upper()}_MCP_CA_FILE", os.environ["OCTOP_EAC_TEST_CERT"])


@asynccontextmanager
async def listen_eac_identity(app):
    address = urlsplit(os.environ["OCTOP_EAC_TEST_ORIGIN"])
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=address.hostname,
            port=address.port,
            ssl_certfile=os.environ["OCTOP_EAC_TEST_CERT"],
            ssl_keyfile=os.environ["OCTOP_EAC_TEST_KEY"],
            lifespan="off",
            log_level="warning",
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    pytest.fail("Octop TLS listener exited")
                await asyncio.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
