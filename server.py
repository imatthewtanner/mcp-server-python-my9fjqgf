import hmac
import os
import re

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

mcp = MCPServer("my-mcp-server", log_level="WARNING")


@mcp.tool()
def hello(name: str) -> str:
    """Say hello to someone."""
    return f"Hello, {name}!"


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.expected = token.encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or (
            scope["path"] == "/health" and scope["method"] in {"GET", "HEAD"}
        ):
            await self.app(scope, receive, send)
            return

        auth = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
        if len(auth) == 1:
            scheme, _, value = auth[0].partition(b" ")
            if scheme.lower() == b"bearer" and hmac.compare_digest(value, self.expected):
                await self.app(scope, receive, send)
                return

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
    app.add_middleware(BearerAuthMiddleware, token=token)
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
