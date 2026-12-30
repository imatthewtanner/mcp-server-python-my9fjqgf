import hashlib
import hmac
import json
import math
import time
from collections import deque
from importlib.metadata import version
from threading import Lock

from mcp.types import ToolAnnotations
import os
import re

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

mcp = MCPServer("my-mcp-server", log_level="WARNING")


READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False,
                            idempotent_hint=True, open_world_hint=False)
STARTED = time.monotonic()
LIMIT = 60
WINDOW = 60
COUNTS = {"admitted": 0, "rate_limited": 0, "unauthorized": 0}
LOCK = Lock()


@mcp.tool(annotations=READ_ONLY)
def hello(name: str) -> str:
    """Say hello to someone."""
    return f"Hello, {name}!"


@mcp.tool(annotations=READ_ONLY)
def get_service_status() -> str:
    """Report this MCP process's liveness and uptime, excluding downstream services."""
    return json.dumps({"service": "my-mcp-server", "status": "ok",
                       "uptime_seconds": int(time.monotonic() - STARTED)})


@mcp.tool(annotations=READ_ONLY)
def get_release_info() -> str:
    """Read the deployed commit prefix and MCP SDK version."""
    commit = os.getenv("RENDER_GIT_COMMIT", "")
    return json.dumps({"commit": commit[:12] if re.fullmatch("[a-f0-9]{40}", commit) else "unknown",
                       "mcp_sdk": version("mcp")})


@mcp.tool(annotations=READ_ONLY)
def get_request_metrics() -> str:
    """Get process-wide HTTP admission counts since start, excluding public health checks."""
    with LOCK:
        return json.dumps({**COUNTS, "limit_per_client": LIMIT, "window_seconds": WINDOW})


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp, digests: tuple[bytes, ...]) -> None:
        self.app = app
        self.windows = {digest: deque() for digest in digests}

    def retry_after(self, digest: bytes) -> int:
        with LOCK:
            now = time.monotonic()
            window = self.windows[digest]
            while window and window[0] <= now - WINDOW:
                window.popleft()
            if len(window) >= LIMIT:
                COUNTS["rate_limited"] += 1
                return math.ceil(window[0] + WINDOW - now)
            window.append(now)
            COUNTS["admitted"] += 1
            return 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or (
            scope["path"] == "/health" and scope["method"] in {"GET", "HEAD"}
        ):
            await self.app(scope, receive, send)
            return

        auth = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
        if len(auth) == 1:
            scheme, _, value = auth[0].partition(b" ")
            digest = hashlib.sha256(value).digest()
            if scheme.lower() == b"bearer" and any(
                hmac.compare_digest(digest, known) for known in self.windows
            ):
                delay = self.retry_after(digest)
                if delay:
                    response = JSONResponse(
                        {"error": "Rate limit exceeded"}, status_code=429,
                        headers={"Retry-After": str(delay), "Cache-Control": "no-store"},
                    )
                    await response(scope, receive, send)
                    return
                await self.app(scope, receive, send)
                return

        with LOCK:
            COUNTS["unauthorized"] += 1
        response = JSONResponse(
            {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Unauthorized"}, "id": None},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        )
        await response(scope, receive, send)


def create_app():
    token = os.getenv("MCP_API_TOKEN", "")
    if len(token) < 32 or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise RuntimeError("MCP_API_TOKEN must be a random bearer token of at least 32 characters.")
    host = os.getenv("RENDER_EXTERNAL_HOSTNAME")
    if "RENDER" in os.environ and not host:
        raise RuntimeError("Missing Render hostname.")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[host] if host else ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*"],
        allowed_origins=[f"https://{host}"] if host else ["http://localhost:*", "http://127.0.0.1:*"],
    )
    app = mcp.streamable_http_app(
        stateless_http=True, transport_security=security, max_request_body_size=65536
    )
    digests = [hashlib.sha256(token.encode("ascii")).digest()]
    extra = os.getenv("MCP_CLIENT_SHA256", "")
    if extra:
        for item in extra.split(","):
            if not re.fullmatch("[a-f0-9]{64}", item) or len(digests) >= 100:
                raise RuntimeError("Invalid MCP client configuration")
            digests.append(bytes.fromhex(item))
    app.add_middleware(BearerAuthMiddleware, digests=tuple(digests))
    return app


if __name__ == "__main__":
    uvicorn.run(
        create_app(),
        host="0.0.0.0" if os.getenv("RENDER_EXTERNAL_HOSTNAME") else "127.0.0.1",
        port=int(os.getenv("PORT", "10000")),
        access_log=False,
        ws="none",
        limit_concurrency=64,
    )
