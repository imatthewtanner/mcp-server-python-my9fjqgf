import secrets
import json
import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from server import create_app

TOKEN = secrets.token_urlsafe(32)
BASE_URL = "http://localhost"
MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1.0.0"},
    },
}


def parse_sse_data(text: str) -> dict:
    """Extract the JSON payload from an SSE response."""
    for line in text.strip().splitlines():
        if line.startswith("data: "):
            return json.loads(line[len("data: "):])
    raise ValueError(f"No data line in SSE response: {text}")


@pytest.fixture(scope="module")
async def managed_app():
    """Single app with lifespan for the entire test module."""
    with pytest.MonkeyPatch.context() as env:
        env.setenv("MCP_API_TOKEN", TOKEN)
        env.delenv("RENDER", raising=False)
        env.delenv("RENDER_EXTERNAL_HOSTNAME", raising=False)
        app = create_app()
    async with LifespanManager(app):
        yield app


@pytest.fixture
def authed_headers():
    return {**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"}


@pytest.mark.anyio
async def test_health(managed_app):
    async with AsyncClient(
        transport=ASGITransport(app=managed_app), base_url=BASE_URL
    ) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.anyio
async def test_mcp_no_token_when_required(managed_app):
    async with AsyncClient(
        transport=ASGITransport(app=managed_app), base_url=BASE_URL
    ) as client:
        resp = await client.post("/mcp", headers=MCP_HEADERS, json=INIT_BODY)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == -32001


@pytest.mark.anyio
async def test_mcp_wrong_token(managed_app):
    headers = {**MCP_HEADERS, "Authorization": "Bearer wrong-token"}
    async with AsyncClient(
        transport=ASGITransport(app=managed_app), base_url=BASE_URL
    ) as client:
        resp = await client.post("/mcp", headers=headers, json=INIT_BODY)
    assert resp.status_code == 401


@pytest.mark.anyio
async def test_mcp_correct_token(managed_app, authed_headers):
    async with AsyncClient(
        transport=ASGITransport(app=managed_app), base_url=BASE_URL
    ) as client:
        resp = await client.post("/mcp", headers=authed_headers, json=INIT_BODY)
    assert resp.status_code == 200
    data = parse_sse_data(resp.text)
    assert data["result"]["serverInfo"]["name"] == "my-mcp-server"


@pytest.mark.parametrize("token", [None, "", " ", "weak", " " * 44])
def test_invalid_config(monkeypatch, token):
    if token is None:
        monkeypatch.delenv("MCP_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("MCP_API_TOKEN", token)
    with pytest.raises(RuntimeError, match="MCP_API_TOKEN"):
        create_app()


@pytest.mark.anyio
async def test_tool_call(managed_app, authed_headers):
    async with AsyncClient(
        transport=ASGITransport(app=managed_app), base_url=BASE_URL
    ) as client:
        resp = await client.post(
            "/mcp", headers=authed_headers, json=INIT_BODY
        )
        assert resp.status_code == 200

        tool_body = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "hello", "arguments": {"name": "World"}},
        }
        resp = await client.post(
            "/mcp", headers=authed_headers, json=tool_body
        )
        assert resp.status_code == 200
        data = parse_sse_data(resp.text)
        assert data["result"]["content"][0]["text"] == "Hello, World!"


@pytest.mark.anyio
async def test_staging_boundaries(monkeypatch, authed_headers):
    host = "staging.example.com"
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", host)
    monkeypatch.setenv("MCP_API_TOKEN", TOKEN)
    app = create_app()
    async with LifespanManager(app), AsyncClient(
        transport=ASGITransport(app=app), base_url=f"https://{host}"
    ) as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.post("/health")).status_code == 401
        assert (await client.get("/mcp")).headers["www-authenticate"] == "Bearer"
        duplicates = [("authorization", f"Bearer {TOKEN}")] * 2
        assert (await client.post("/mcp", headers=duplicates)).status_code == 401
        for extra, status in [
            ({}, 200),
            ({"origin": "https://untrusted.example"}, 403),
            ({"host": "untrusted.example"}, 421),
        ]:
            response = await client.post("/mcp", headers=authed_headers | extra, json=INIT_BODY)
            assert response.status_code == status
        response = await client.post("/mcp", headers=authed_headers, content=b"x" * 65537)
        assert response.status_code == 413


@pytest.mark.anyio
async def test_client_windows(monkeypatch):
    import hashlib
    import server

    second = secrets.token_urlsafe(32)
    monkeypatch.setenv("MCP_API_TOKEN", TOKEN)
    monkeypatch.setenv("MCP_CLIENT_SHA256", hashlib.sha256(second.encode()).hexdigest())
    monkeypatch.delenv("RENDER_EXTERNAL_HOSTNAME", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(server, "LIMIT", 1)
    app = create_app()
    async with LifespanManager(app), AsyncClient(
        transport=ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        async def send(token):
            return await client.post("/mcp", json=INIT_BODY, headers={
                **MCP_HEADERS, "Authorization": f"Bearer {token}",
                "X-Forwarded-For": "192.0.2.1",
            })
        assert (await send(TOKEN)).status_code == 200
        blocked = await send(TOKEN)
        assert blocked.status_code == 429
        assert 1 <= int(blocked.headers["retry-after"]) <= 60
        assert (await send(second)).status_code == 200
        assert (await client.get("/health")).status_code == 200
        monkeypatch.setattr(server, "WINDOW", 0)
        assert (await send(TOKEN)).status_code == 200


@pytest.mark.anyio
async def test_read_only_tools(managed_app, authed_headers):
    async with AsyncClient(transport=ASGITransport(app=managed_app), base_url=BASE_URL) as client:
        async def rpc(method, params):
            response = await client.post("/mcp", headers=authed_headers, json={
                "jsonrpc": "2.0", "method": method, "id": 2, "params": params,
            })
            return parse_sse_data(response.text)["result"]
        tools = {t["name"]: t for t in (await rpc("tools/list", {}))["tools"]}
        for name, key in [("get_service_status", "uptime_seconds"),
                          ("get_release_info", "mcp_sdk"), ("get_request_metrics", "admitted")]:
            assert tools[name]["annotations"]["readOnlyHint"]
            reply = await rpc("tools/call", {"name": name, "arguments": {}})
            assert key in json.loads(reply["content"][0]["text"])
            assert TOKEN not in str(reply)
