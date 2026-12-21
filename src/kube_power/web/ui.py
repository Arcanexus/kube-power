"""The pages: Cards (default), Table and Nodes views of the same apps, the history, the detail panel and the stop
confirmation. Rendered on the server for the first paint, then kept live by kube-power.js (SSE + refetch).
The UI is in French; the API and the logs stay in English."""

from __future__ import annotations

import asyncio
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from kube_power.model import AppState
from kube_power.web import api, login
from kube_power.web.templating import STATIC, templates

VIEWS = ("cards", "table", "nodes")
VIEW_LABELS = {"cards": ("Cartes", "grid"), "table": ("Tableau", "list"), "nodes": ("Nœuds", "bars")}
GROUPS = {"category": "catégorie", "namespace": "namespace", "cluster": "cluster"}
NO_CATEGORY = "Sans catégorie"
# Each state has a word and a shape (icon), never only a colour.
STATE_WORDS = {
    "on": "allumée",
    "stopping": "extinction…",
    "off": "éteinte",
    "starting": "démarrage…",
    "error": "erreur",
    "interrupted": "interrompue",
}
STATE_ICONS = {
    "on": "ok",
    "stopping": "loader",
    "off": "power-off",
    "starting": "loader",
    "error": "error",
    "interrupted": "warning",
}
ACTION_WORDS = {"stop": "extinction", "start": "démarrage"}
READONLY = "lecture seule"


def _number(value: float, decimals: int) -> str:
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def mem(value: int | float | None) -> str:
    """Bytes in French binary units: 2 Gio, 1,5 Gio, 512 Mio."""
    if value is None:
        return "–"
    if value >= 1024**3:
        return f"{_number(value / 1024**3, 1)} Gio"
    return f"{_number(value / 1024**2, 0) or '0'} Mio"


def cpu(value: float | None) -> str:
    if value is None:
        return "–"
    return f"{_number(value, 2) or '0'} CPU"


def when(value: str) -> str:
    """2026-12-21T10:00:00Z → 21/12/2026 10:00 UTC (kube-power.js shows it in the browser's time zone)."""
    if len(value) < 16:
        return value
    return f"{value[8:10]}/{value[5:7]}/{value[:4]} {value[11:16]} UTC"


templates.env.globals.update(
    STATE_WORDS=STATE_WORDS,
    STATE_ICONS=STATE_ICONS,
    ACTION_WORDS=ACTION_WORDS,
    READONLY=READONLY,
    VIEW_LABELS=VIEW_LABELS,
    can=login.can,
    current_user=login.current_user,
)
templates.env.filters.update(mem=mem, cpu=cpu, when=when)


class CachedStaticFiles(StaticFiles):
    """Versioned URLs (asset()) are immutable, the others are checked again each time (like kube-tower)."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        versioned = b"v=" in scope.get("query_string", b"")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "no-cache"
        return response


def _clusters(request: Request, cluster: str | None) -> list[str]:
    """The clusters shown: the one chosen (403 if not visible, 404 if unknown), else every visible one."""
    if cluster:
        api._visible(request, cluster)
        return [cluster]
    return sorted(c for c in api._cache(request).clusters() if login.sees(c))


def _query(**params) -> str:
    kept = {k: v for k, v in params.items() if v}
    return f"?{urlencode(kept)}" if kept else ""


def _apps(request: Request, clusters: list[str]) -> list[dict]:
    cache = api._cache(request)
    return [api._app_dict(request, a) for a in sorted(cache.apps(clusters), key=lambda a: (a.cluster, a.name))]


def _page(request: Request, template: str, view: str, cluster: str | None, **context) -> HTMLResponse:
    cache = api._cache(request)
    context.update(
        view=view,
        cluster=cluster or "",
        visible_clusters=sorted(c for c in cache.clusters() if login.sees(c)),
        query=_query(cluster=cluster),
        login_enabled=login.current.get()[0],
    )
    return templates.TemplateResponse(request, template, context)


def _grouped(apps: list[dict], group: str) -> list[tuple[str, list[dict]]]:
    groups: dict[str, list[dict]] = {}
    for app in apps:
        if group == "cluster":
            key = app["cluster"]
        elif group == "namespace":
            key = ", ".join(app["namespaces"]) or app["namespace"]
        else:
            key = app["category"] or NO_CATEGORY
        groups.setdefault(key, []).append(app)
    return sorted(groups.items(), key=lambda kv: (kv[0] == NO_CATEGORY, kv[0].lower()))


def mount(app: FastAPI) -> None:
    app.mount("/static", CachedStaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    async def home(request: Request, view: str = "", cluster: str = "") -> Response:
        # The view remembered by the browser is added by kube-power.js to the links to "./".
        target = view if view in VIEWS else "cards"
        return RedirectResponse(target + _query(cluster=cluster), 303)

    @app.get("/cards", include_in_schema=False)
    async def cards(request: Request, cluster: str = "", group: str = "category") -> HTMLResponse:
        group = group if group in GROUPS else "category"
        apps = _apps(request, _clusters(request, cluster))
        return _page(request, "cards.html", "cards", cluster, groups=_grouped(apps, group), group=group, group_names=GROUPS)

    @app.get("/table", include_in_schema=False)
    async def table(request: Request, cluster: str = "") -> HTMLResponse:
        apps = sorted(_apps(request, _clusters(request, cluster)), key=lambda a: -a["resources"]["memRequest"])
        namespaces = sorted({n for a in apps for n in a["namespaces"]})
        return _page(request, "table.html", "table", cluster, apps=apps, namespaces=namespaces)

    @app.get("/nodes", include_in_schema=False)
    async def nodes(request: Request, cluster: str = "") -> HTMLResponse:
        cache = api._cache(request)
        shown = []
        for name in _clusters(request, cluster):
            reachable, error = cache.reachable(name)
            shown.append({"name": name, "reachable": reachable, "error": error, "nodes": cache.node_usage(name)})
        return _page(request, "nodes.html", "nodes", cluster, clusters=shown)

    @app.get("/history", include_in_schema=False)
    async def history(request: Request, cluster: str = "", app: str = "", user: str = "") -> HTMLResponse:
        _clusters(request, cluster)
        store = request.app.state.history
        entries = []
        if store is not None:
            found = await asyncio.to_thread(store.list, cluster or None, app or None, user or None)
            entries = [e for e in found if login.sees(e.cluster)]
        return _page(request, "history.html", "history", cluster, entries=entries, app_filter=app, user_filter=user)

    def _found(request: Request, cluster: str, name: str):
        app_ = api._app(request, cluster, name)
        return app_, api._app_dict(request, app_)

    @app.get("/apps/{cluster}/{name}", include_in_schema=False)
    async def detail(request: Request, cluster: str, name: str) -> HTMLResponse:
        found, data = _found(request, cluster, name)
        steps, blockers = api._plan(request, found, "start" if found.state == AppState.OFF else "stop")
        store = request.app.state.history
        entries = await asyncio.to_thread(store.list, cluster, name) if store is not None else []
        pods = api._cache(request).pods(cluster, name)
        context = {"app": data, "steps": steps, "blockers": blockers, "pods": pods, "entries": entries[:10]}
        return templates.TemplateResponse(request, "_app_detail.html", context)

    @app.get("/apps/{cluster}/{name}/confirm", include_in_schema=False)
    async def confirm(request: Request, cluster: str, name: str) -> HTMLResponse:
        found, data = _found(request, cluster, name)
        steps, blockers = api._plan(request, found, "stop")
        if not login.can("power"):
            blockers = [*blockers, READONLY]
        return templates.TemplateResponse(request, "_confirm.html", {"app": data, "steps": steps, "blockers": blockers})
