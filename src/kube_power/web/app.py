"""The FastAPI application: pages, API, live events, login, CSRF protection and Dex (adapted from kube-tower's
create_app). The process wiring (clusters, watches, metrics port) is in main.py."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware

from kube_power import __version__
from kube_power.actions import Actions
from kube_power.auth import Authenticator
from kube_power.config import Settings
from kube_power.history import History
from kube_power.kubeops import KubeOps
from kube_power.logger import LogBuffer
from kube_power.notify import Notifier
from kube_power.power import PowerExecutor
from kube_power.schedule import Scheduler
from kube_power.state import StateCache
from kube_power.web import api, ui
from kube_power.web.csrf import add_csrf_protection
from kube_power.web.dex import add_dex_proxy
from kube_power.web.i18n import add_language
from kube_power.web.login import add_login
from kube_power.web.security import add_api_docs, add_security_headers


def _add_mcp(app: FastAPI):
    """The MCP server, whose SDK is only loaded when it is on."""
    try:
        from kube_power.web.mcp import add_mcp
    except ModuleNotFoundError as exc:
        raise ValueError(
            f"mcp.enabled: the MCP SDK is not installed ({exc}). The arm/v7 image has none: run kube-power on an amd64 or arm64 "
            "node, or set mcp.enabled to false"
        ) from exc
    return add_mcp(app)


def create_app(
    settings: Settings,
    cache: StateCache,
    history: History | None = None,
    executor: Callable[[KubeOps], PowerExecutor] | None = None,
    background: bool = True,
    auth: Authenticator | None = None,
) -> FastAPI:
    """`executor` makes the executor of an action from the KubeOps of its cluster; `background` runs the watches
    of the cache and the schedule rules for the life of the app (off in tests, which feed the cache themselves)."""

    notifier = Notifier(settings.notifications, settings.auth.url)
    actions = Actions(cache, settings, executor or (lambda ops: PowerExecutor(ops, history=history)), notifier.add)

    mcp = None  # the server of /mcp, made below

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loops = [asyncio.create_task(cache.run())] if background else []
        if background and settings.schedules.rules:
            loops.append(asyncio.create_task(Scheduler(settings, cache, actions, history).run()))
        if background and settings.notifications.targets:
            loops.append(asyncio.create_task(notifier.run()))
        async with mcp.session_manager.run() if mcp else contextlib.nullcontext():
            yield
        for running in [*loops, *actions.tasks]:
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running

    app = FastAPI(
        title="kube-power", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url="/api/openapi.json"
    )
    app.state.settings, app.state.cache, app.state.history = settings, cache, history
    app.state.actions, app.state.notifier = actions, notifier
    app.state.logs = LogBuffer()  # empty: main.py gives the one the logs go to
    app.include_router(api.router)
    ui.mount(app)
    add_api_docs(app)
    if settings.mcp.enabled:
        mcp = _add_mcp(app)
    # first, so the closest to the pages: it knows their size. It leaves the live events alone
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
    add_csrf_protection(app)
    if settings.auth.enabled:
        auth = auth or Authenticator(settings.auth)
        tokens = None
        if settings.mcp.enabled and settings.mcp.oauth.enabled:
            from kube_power.web.oauth import TokenChecker, add_metadata  # here: its library comes with the MCP SDK

            tokens = TokenChecker(settings.auth, settings.mcp.oauth)
            add_metadata(app, tokens)
        add_login(app, auth, tokens=tokens)
        if settings.auth.dex_url:
            add_dex_proxy(app, settings.auth.dex_url, settings.auth.oidc.issuer)
    add_language(app)  # after the login, so before it: the login page follows it too
    add_security_headers(app)  # last, so on every answer, the refusals too
    return app
