"""Octop — smarter self-hosted AI assistant (multi-user, multi-agent)."""

from __future__ import annotations

import os

from octop.infra.utils.httpx_proxy import install_httpx_cidr_no_proxy

__version__ = "1.0.2rc1"

# websockets 15 auto-selects the system proxy. On macOS ``proxy_bypass`` does
# not exclude ``localhost:9222``, so local CDP connects get routed to a SOCKS
# proxy and fail without ``python-socks``. ``127.0.0.1`` is bypassed correctly.
# Explicit user configuration always wins.
os.environ.setdefault("BROWSER_USE_CDP_HOST", "127.0.0.1")

# httpx 0.28 treats NO_PROXY CIDR as an exact IP (see issue #1347). Patch once
# at import so CLI, ``octop run``, and in-process harness clients all honor it.
install_httpx_cidr_no_proxy()
