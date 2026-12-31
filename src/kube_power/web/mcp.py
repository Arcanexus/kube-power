"""MCP server on /mcp: an AI looks at the apps and turns them off and on with the official SDK, stateless (docs/mcp.md).

The login (web/login.py) finds the user of the request, as for the API, and each tool calls the handler of the API with
that request: what a key sees and may do is decided at one place. Imported only when mcp.enabled is true.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from kube_power import __version__
from kube_power.model import AppState
from kube_power.web import api, login

log = logging.getLogger(__name__)

INSTRUCTIONS = """kube-power turns the Argo CD applications of Kubernetes clusters off and on, to free their resources.
Start with get_summary or list_apps. An app has a cluster and a name; its state is on, stopping, off, starting, error or
interrupted. Its kind is simple or operator when it has a switch, protected or unstoppable when it has none (reason says why).
Turning an app off cuts it for everyone who uses it: do it only when the person asked for that app. A stop and a start run in the
background: they answer at once, then list_apps tells how it goes; an app ends up on, off or in error.
CPU is in cores, memory in bytes, dates in UTC. A key left out of an answer is empty or not measured."""

State = Literal["on", "stopping", "off", "starting", "error", "interrupted"]
NEEDS = {"stop_app": "power", "start_app": "power"}  # tool: the permission it needs, none for the others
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


class Server(MCPServer):
    """Each caller only sees, and calls, the tools of its permissions."""

    async def list_tools(self):
        return [t for t in await super().list_tools() if t.name not in NEEDS or login.can(NEEDS[t.name])]

    async def call_tool(self, name, arguments, context=None):
        if name in NEEDS and not login.can(NEEDS[name]):
            user = login.current_user()
            log.warning("%s (%s) not allowed to call %s: permission %s needed", user.name, user.role, name, NEEDS[name])
            raise ToolError(f"permission {NEEDS[name]} needed for {name}")
        return await super().call_tool(name, arguments, context)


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


def _action_tools(server: MCPServer) -> None:
    async def act(ctx: Context, cluster: str, name: str, action: str, target: AppState, confirmed: bool = True) -> dict:
        request = _request(ctx)
        app = api._app(request, cluster, name)
        if app.state == target:
            return {"state": app.state.value, "note": f"already {app.state.value}, nothing to do"}
        if not confirmed and app.switchable and api.loses_data(request, app):
            raise ToolError(
                f"{name} loses data each time it stops. Ask the person if they accept it, "
                "then call again with confirm_data_loss: true"
            )
        answer = await api._act(request, cluster, name, action)
        body = json.loads(answer.body)
        if answer.status_code != 202:
            raise ToolError(body["error"])
        return body

    @server.tool(title="Plan", annotations=READ, structured_output=False)
    async def plan_action(ctx: Context, cluster: str, app: str) -> str:
        """What turning an app off would do, or on when it is off: the steps, the CPU and memory freed, whether it loses
        data, and what refuses it now (blockers). Changes nothing."""

        async def planned() -> dict:
            request = _request(ctx)
            found = api._app(request, cluster, app)
            action = "start" if found.state == AppState.OFF else "stop"
            return {"action": action, "losesData": api.loses_data(request, found), **await api.plan(request, cluster, app)}

        return await _say(planned())

    @server.tool(
        title="Turn off",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False),
        structured_output=False,
    )
    async def stop_app(ctx: Context, cluster: str, app: str, confirm_data_loss: bool = False) -> str:
        """Turn an app off: its workloads go to 0, nothing is deleted, and it stays off until someone or a schedule rule turns
        it on. confirm_data_loss: only once the person accepted to lose the data of an app that keeps it nowhere else."""
        return await _say(act(ctx, cluster, app, "stop", AppState.OFF, confirm_data_loss))

    @server.tool(
        title="Turn on",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False),
        structured_output=False,
    )
    async def start_app(ctx: Context, cluster: str, app: str) -> str:
        """Turn an app back on, as it was before its stop."""
        return await _say(act(ctx, cluster, app, "start", AppState.ON))


def add_mcp(app: FastAPI) -> MCPServer:
    """Serve /mcp. The caller runs `session_manager.run()` for the life of the application."""
    server = Server(
        "kube-power", title="kube-power", version=__version__, instructions=INSTRUCTIONS, subscriptions=False, log_level=None
    )
    _reading_tools(server)
    _action_tools(server)
    # The check of the Origin is the one of the whole application (web/csrf.py), which knows its public address
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    served = server.streamable_http_app(
        streamable_http_path=login.MCP_PATH, stateless_http=True, json_response=True, transport_security=security
    )
    app.router.routes.extend(served.routes)  # not a mount: the request then keeps the application the tools read
    return server
