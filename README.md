# MCP Server Template (Python)

A minimal [Model Context Protocol](https://modelcontextprotocol.io/) server template for [Render](https://render.com). Fork it, add your own tools, and deploy.

## What's included

- A working MCP server using the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) with Streamable HTTP transport
- Bearer token authentication via `MCP_API_TOKEN` (auto-generated on deploy)
- One example tool (`hello`) to show the pattern
- A `/health` endpoint for Render's health checks
- A `render.yaml` Blueprint for one-click deployment
- An `AGENTS.md` so AI coding assistants can scaffold new tools for you

> **Note:** This template deploys on the free plan by default. Free services spin down after 15 minutes of inactivity, causing cold starts of 30-60 seconds on the next request. MCP clients may time out during this delay. For reliable use, upgrade to a [paid plan](https://render.com/pricing) in the Render Dashboard — the Starter plan keeps your service running continuously.

## Getting started locally

```bash
git clone https://github.com/imatthewtanner/mcp-server-python-my9fjqgf.git
cd mcp-server-python-my9fjqgf
pip install -r requirements.txt
export MCP_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python server.py
```

The server starts on `http://localhost:10000`. The MCP endpoint is at `/mcp`.

## Running tests

```bash
pip install -r requirements-test.txt
python -m pytest
```

## Authentication

The server authenticates requests using a bearer token. Render's Blueprint auto-generates a random `MCP_API_TOKEN` on first deploy.

To find your token after deploying, go to **Render Dashboard > your service > Environment** and copy the `MCP_API_TOKEN` value.

Clients must include the token in the `Authorization` header:

```
Authorization: Bearer YOUR_TOKEN
```

A random bearer token of at least 32 characters is required on every startup.
Only GET and HEAD on `/health` are public. Local runs bind to loopback.
On Render, the server accepts its external hostname and same-origin requests
or non-browser clients that omit Origin. MCP payloads are limited to 64 KiB.
Access logging is disabled to avoid logging query strings. The process
limits simultaneous connections to 64. This is not a per-client rate limit.

### Managing your token

After the initial deploy, the token is yours to manage:

- **Rotate it** by updating `MCP_API_TOKEN` in the Render Dashboard under **Environment**. The service restarts automatically with the new value.
- **Generate a new token** with any of these:
  - `openssl rand -base64 32`
  - `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
  - A password manager's generator (1Password, Bitwarden, etc.)
- **Don't commit tokens** to source control. Use environment variables or `.env` files (which are in `.gitignore`).
- For multi-user or production setups, consider upgrading to [OAuth 2.1](https://spec.modelcontextprotocol.io/specification/2025-03-26/basic/authorization/).

## Connecting to your MCP server

After deploying to Render, your MCP endpoint is available at:

```
https://your-service-name.onrender.com/mcp
```

### Cursor

Add to your project's `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "my-mcp-server": {
      "url": "https://your-service-name.onrender.com/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_TOKEN"
      }
    }
  }
}
```

### Claude Desktop

Add to your Claude Desktop config:

```json
{
  "mcpServers": {
    "my-mcp-server": {
      "type": "streamable-http",
      "url": "https://your-service-name.onrender.com/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_TOKEN"
      }
    }
  }
}
```

### Codex

```bash
codex mcp add --transport streamable-http \
  --url https://your-service-name.onrender.com/mcp \
  --header "Authorization: Bearer YOUR_TOKEN" \
  my-mcp-server
```

Or add to `.codex/config.toml`:

```toml
[mcp_servers.my-mcp-server]
url = "https://your-service-name.onrender.com/mcp"
http_headers = { Authorization = "Bearer YOUR_TOKEN" }
```

## Adding tools

Add tools to `server.py` by decorating a function with `@mcp.tool()`:

```python
@mcp.tool()
def fetch_weather(city: str, units: str = "celsius") -> str:
    """Get the current weather for a city."""
    # your implementation here
    return f"Weather for {city}"
```

The docstring becomes the tool's description, which MCP clients show to LLMs. Always write a clear one.

> This repo includes an `AGENTS.md` file. If you use an AI coding assistant (Cursor, Copilot, Codex, Windsurf, etc.), you can ask it to "add a new tool" and it will follow the conventions in `AGENTS.md` automatically.

## Project structure

```
server.py              MCP server with example tool and health check
requirements.txt       Python dependencies
render.yaml            Render Blueprint for deployment
.env.example           Environment variable reference
tests/test_server.py   Test suite (auth, health, tool calls)
pyproject.toml         pytest configuration
AGENTS.md              Instructions for AI coding assistants
CLAUDE.md              Pointer to AGENTS.md for Claude Code
```

## Learn more

- [MCP specification](https://spec.modelcontextprotocol.io/)
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- [Render Blueprints](https://render.com/docs/infrastructure-as-code)

## Staging observer

Use the saved OpenAI agent from a separate client environment. Keep the OpenAI
key off the Render service. Set OPENAI_API_KEY in the caller environment or
in a private, mode 0600 .env.local. Set STAGING_AGENT_ID and STAGING_VAULT_ID
in the environment or in .env.agent. Both files are ignored by Git.

```sh
python -m venv .venv-agent
.venv-agent/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-agent.txt
.venv-agent/bin/python staging_agent.py
```

The default report uses get_service_status, get_release_info and
get_request_metrics. These are process observations, not production checks.
The saved agent has no sandbox and only these three tools. The vault binds a
dedicated bearer credential to the staging /mcp URL. Use --create only to
create a separate saved agent. It does not provision another vault.

Each authenticated client gets 60 HTTP requests in a rolling 60 seconds.
A 429 response includes Retry-After in seconds. The existing MCP_API_TOKEN
remains valid. For additional clients, provision independent, random
credentials (at least 32 random bytes each) in a trusted secret manager.
MCP_CLIENT_SHA256 accepts comma-separated lowercase SHA-256 hex digests of
the exact ASCII tokens. Remove a digest and redeploy to revoke access.
Clients sharing a token share a quota. Counters and quotas reset on restart
and are local to one worker. Use a shared rate limiter before scaling out.
Health checks bypass quotas. Unauthenticated traffic needs edge protection.
