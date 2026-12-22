"""The FastAPI application: pages, API, live events, login, CSRF protection and Dex (adapted from kube-tower's
create_app). The process wiring (clusters, watches, metrics port) is in main.py."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from kube_power import __version__
from kube_power.auth import Authenticator
from kube_power.config import Settings
from kube_power.history import History
from kube_power.kubeops import KubeOps
from kube_power.power import PowerExecutor
from kube_power.state import StateCache
from kube_power.web import api, ui
from kube_power.web.csrf import add_csrf_protection
from kube_power.web.dex import add_dex_proxy
from kube_power.web.i18n import add_language
from kube_power.web.login import add_login


def create_app(
    settings: Settings,
    cache: StateCache,
    history: History | None = None,
    executor: Callable[[KubeOps], PowerExecutor] | None = None,
    background: bool = True,
    auth: Authenticator | None = None,
) -> FastAPI:
    """`executor` makes the executor of an action from the KubeOps of its cluster; `background` runs the watches
    of the cache for the life of the app (off in tests, which feed the cache themselves)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(cache.run()) if background else None
        yield
        for running in [task, *app.state.tasks]:
            if running is None:
                continue
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running

    app = FastAPI(
        title="kube-power", version=__version__, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json"
    )
    app.state.settings, app.state.cache, app.state.history = settings, cache, history
    app.state.executor = executor or (lambda ops: PowerExecutor(ops, history=history))
    app.state.tasks = set()  # actions running in the background
    app.include_router(api.router)
    ui.mount(app)
    add_csrf_protection(app)
    if settings.auth.enabled:
        auth = auth or Authenticator(settings.auth)
        add_login(app, auth)
        if settings.auth.dex_url:
            add_dex_proxy(app, settings.auth.dex_url, settings.auth.oidc.issuer)
    add_language(app)  # last, so first to run: the login page follows it too
    return app
