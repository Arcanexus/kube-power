"""MCP server on /mcp: an AI looks at the apps with the official SDK, stateless (docs/mcp.md).

The login (web/login.py) finds the user of the request, as for the API, and each tool calls the handler of the API with
that request: what a key sees and may do is decided at one place. Imported only when mcp.enabled is true.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from kube_power import __version__
from kube_power.web import api, login

INSTRUCTIONS = """kube-power turns the Argo CD applications of Kubernetes clusters off and on, to free their resources.
Start with get_summary or list_apps. An app has a cluster and a name; its state is on, stopping, off, starting, error or
interrupted. Its kind is simple or operator when it has a switch, protected or unstoppable when it has none (reason says why).
CPU is in cores, memory in bytes, dates in UTC. A key left out of an answer is empty or not measured."""

State = Literal["on", "stopping", "off", "starting", "error", "interrupted"]
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _without_empty(value: Any) -> Any:
    """An AI pays for each word it reads: the keys with nothing to say are left out."""
    if isinstance(value, dict):
        return {k: _without_empty(v) for k, v in value.items() if v not in ("", None)}
    return [_without_empty(v) for v in value] if isinstance(value, list) else value


async def _say(answer: Awaitable[Any]) -> str:
    """The answer of a handler of the API as compact JSON; its refusal as an error the AI can read."""
    try:
        return json.dumps(_without_empty(await answer), ensure_ascii=False, separators=(",", ":"))
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from None


def _request(ctx: Context) -> Request:
    return ctx.request_context.request


def _reading_tools(server: MCPServer) -> None:
    def tool(title: str):
        return server.tool(title=title, annotations=READ, structured_output=False)

    @tool("Summary")
    async def get_summary(ctx: Context) -> str:
        """How many apps are on, off, busy or in error, and the CPU and memory that the apps that are off free."""
        return await _say(api.summary(_request(ctx)))

    @tool("Apps")
    async def list_apps(ctx: Context, cluster: str | None = None, state: State | None = None, name: str | None = None) -> str:
        """The apps with their state, who changed it last, their links and resources. Filters, all optional: the cluster,
        the state, a part of the name."""

        async def found() -> list[dict]:
            return [
                a
                for a in await api.apps(_request(ctx), cluster)
                if (state is None or a["state"] == state) and (name or "").lower() in a["name"].lower()
            ]

        return await _say(found())

    @tool("Clusters")
    async def list_clusters(ctx: Context) -> str:
        """Each cluster: whether it answers, the CPU and memory of its nodes, what is requested and what the apps off free."""
        return await _say(api.clusters(_request(ctx)))

    @tool("Nodes")
    async def list_nodes(ctx: Context, cluster: str) -> str:
        """The nodes of a cluster with their CPU and memory: total, requested and used, with the requests of each app."""
        return await _say(api.nodes(_request(ctx), cluster))

    @tool("Schedules")
    async def list_schedules(ctx: Context) -> str:
        """The rules that turn apps off and on at given times, with their apps and next runs."""
        return await _say(api.schedules(_request(ctx)))

    @tool("History")
    async def get_history(ctx: Context, cluster: str | None = None, app: str | None = None, user: str | None = None) -> str:
        """The last stops and starts, the newest first: when, which app, by whom, and the result."""
        return await _say(api.history(_request(ctx), cluster, app, user))


def add_mcp(app: FastAPI) -> MCPServer:
    """Serve /mcp. The caller runs `session_manager.run()` for the life of the application."""
    server = MCPServer(
        "kube-power", title="kube-power", version=__version__, instructions=INSTRUCTIONS, subscriptions=False, log_level=None
    )
    _reading_tools(server)
    # The check of the Origin is the one of the whole application (web/csrf.py), which knows its public address
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    served = server.streamable_http_app(
        streamable_http_path=login.MCP_PATH, stateless_http=True, json_response=True, transport_security=security
    )
    app.router.routes.extend(served.routes)  # not a mount: the request then keeps the application the tools read
    return server
