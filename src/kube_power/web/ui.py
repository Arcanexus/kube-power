"""The pages: Cards (default), Table and Nodes views of the same apps, the history and the detail
panel. Rendered on the server for the first paint, then kept live by kube-power.js (SSE + refetch).
Its texts are in locales/ (i18n.py); the API and the logs stay in English."""

from __future__ import annotations

import asyncio
import platform
from datetime import UTC, datetime
from urllib.parse import urlencode

import fastapi
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from kube_power.logger import KEPT, LEVELS
from kube_power.model import AppState
from kube_power.placement import NodeFit, Placement
from kube_power.resources import NodeUsage, empty_dirs
from kube_power.web import administration, api, login, planning
from kube_power.web.i18n import COOKIE as LANG_COOKIE
from kube_power.web.i18n import LOCALES, cpu, mem, t
from kube_power.web.templating import STATIC, templates

VIEWS = ("cards", "table", "nodes")
VIEW_ICONS = {"cards": "grid", "table": "list", "nodes": "bars"}
GROUPS = ("category", "namespace", "cluster")
# Each state has a word (state.* in locales/) and a shape (icon), never only a colour.
STATE_ICONS = {
    "on": "ok",
    "stopping": "loader",
    "off": "power-off",
    "starting": "loader",
    "error": "error",
    "interrupted": "warning",
    "skipped": "ban",  # in the history only: a schedule rule that gave up
}


def state_word(state: str) -> str:
    return t(f"state.{state}") if state in STATE_ICONS else state


templates.env.globals.update(
    state_word=state_word,
    STATE_ICONS=STATE_ICONS,
    VIEW_ICONS=VIEW_ICONS,
    can=login.can,
    current_user=login.current_user,
)


class CachedStaticFiles(StaticFiles):
    """Versioned URLs (asset()) are immutable, the others are checked again each time."""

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


def _add_takes(app: dict) -> None:
    """What an app that is off takes back once on, the most real figure known: used before the stop, 7-day peak,
    else reserved. The same choice as takes() in kube-power.js."""
    r = app["resources"]
    for field, key in (("memUsedBefore", "used"), ("memPeak7d", "peak"), ("memRequest", "reserved")):
        if r[field] or key == "reserved":
            r["takes"], r["takes_key"] = r[field], f"nodes.takes_{key}"
            return


def _fit_text(app: str, placement: Placement, fit: NodeFit) -> str:
    """What a node says of an app that is off, all its pods or some of them having room there, or none."""
    if fit.count:
        key = "nodes.preview_fits" if fit.count == placement.total else "nodes.preview_some"
        return t(key, app=app, count=fit.count, total=placement.total)
    if fit.reason == "lacks":
        lacks = [mem(fit.mem_lacks)] if fit.mem_lacks else []
        lacks += [cpu(max(fit.cpu_lacks, 0.01))] if fit.cpu_lacks else []
        return t("nodes.preview_lacks", app=app, missing=" + ".join(lacks))
    return t(f"nodes.refused_{fit.reason}", detail=fit.detail)


def _placement_view(app: dict, placement: Placement, nodes: list[NodeUsage]) -> dict:
    """The preview of a start in the Nodes view: the text, the tone and the memory of the app for each node, and the
    lines of the card."""
    name, shown = app["name"], {}
    for node in nodes:
        fit = placement.nodes[node.name]
        text, tone, size = _fit_text(name, placement, fit), "ok" if fit.count else "warn", 0
        if fit.count:
            share = fit.mem / placement.mem if placement.mem else fit.count / placement.total
            size = round(app["resources"]["takes"] * share) if node.measured else fit.mem
            free = node.mem_capacity - node.mem_used if node.measured else node.mem_alloc - node.mem_req
            if size > free:
                text, tone = t("nodes.preview_tight", app=name), "warn"
            elif fit.mem_limit and fit.mem_limit > free:
                text, tone = t("nodes.preview_over", app=name, mem=mem(fit.mem_limit)), "warn"
        shown[node.name] = {"text": text, "tone": tone, "size": size}
    limits = [mem(placement.mem_limit)] if placement.mem_limit else []
    limits += [cpu(placement.cpu_limit)] if placement.cpu_limit else []
    lines = [
        (t("nodes.card_placed"), t("nodes.card_of", placed=placement.placed, total=placement.total)),
        (t("nodes.preview_app_reserved"), f"{mem(placement.mem)}, {cpu(placement.cpu)}"),
        (t("nodes.card_limit"), ", ".join(limits) or t("nodes.card_none")),
        (t("nodes.card_nodes"), "; ".join(placement.rules)),
        (t("nodes.card_apart"), ", ".join(placement.apart)),
        (t("nodes.card_together"), ", ".join(placement.together)),
    ]
    return {"nodes": shown, "card": [line for line in lines if line[1]]}


def _page(request: Request, template: str, view: str, cluster: str | None, **context) -> HTMLResponse:
    cache = api._cache(request)
    context.update(
        view=view,
        cluster=cluster or "",
        visible_clusters=sorted(c for c in cache.clusters() if login.sees(c)),
        query=_query(cluster=cluster),
        login_enabled=login.current.get()[0],
        chosen_lang=chosen if (chosen := request.cookies.get(LANG_COOKIE, "")) in LOCALES else "auto",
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
            key = app["category"]
        groups.setdefault(key, []).append(app)
    return sorted(groups.items(), key=lambda kv: (not kv[0], kv[0].lower()))


def mount(app: FastAPI) -> None:
    started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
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
        return _page(
            request, "cards.html", "cards", cluster, groups=_grouped(apps, group), group=group, group_names=GROUPS, listed=apps
        )

    @app.get("/table", include_in_schema=False)
    async def table(request: Request, cluster: str = "") -> HTMLResponse:
        apps = sorted(_apps(request, _clusters(request, cluster)), key=lambda a: -a["resources"]["memRequest"])
        namespaces = sorted({n for a in apps for n in a["namespaces"]})
        return _page(request, "table.html", "table", cluster, apps=apps, namespaces=namespaces, listed=apps)

    @app.get("/nodes", include_in_schema=False)
    async def nodes(request: Request, cluster: str = "") -> HTMLResponse:
        cache = api._cache(request)
        names = _clusters(request, cluster)
        listed = _apps(request, names)
        for app_ in listed:
            _add_takes(app_)
        shown = []
        for name in names:
            reachable, error = cache.reachable(name)
            nodes_, apps = cache.node_usage(name), [a for a in listed if a["cluster"] == name]
            placements = cache.placements(name)
            by_name = {a["name"]: a for a in apps}
            shown.append(
                {
                    "name": name,
                    "reachable": reachable,
                    "error": error,
                    "nodes": nodes_,
                    "measured": all(n.measured for n in nodes_),
                    "apps": apps,
                    "by_name": by_name,
                    "placements": {n: _placement_view(by_name[n], p, nodes_) for n, p in placements.items() if n in by_name},
                    "largest": max((n.mem_capacity for n in nodes_), default=0),
                }
            )
        return _page(request, "nodes.html", "nodes", cluster, clusters=shown, listed=listed)

    @app.get("/history", include_in_schema=False)
    async def history(request: Request, cluster: str = "", app: str = "", user: str = "") -> HTMLResponse:
        _clusters(request, cluster)
        store = request.app.state.history
        entries = []
        if store is not None:
            found = await asyncio.to_thread(store.list, cluster or None, app or None, user or None)
            entries = [e for e in found if login.sees(e.cluster)]
        return _page(request, "history.html", "history", cluster, entries=entries, app_filter=app, user_filter=user)

    @app.get("/schedules", include_in_schema=False)
    async def schedules(request: Request, cluster: str = "") -> HTMLResponse:
        plan = planning.view(request, _clusters(request, cluster), bool(cluster))
        return _page(request, "schedules.html", "schedules", cluster, plan=plan)

    def _found(request: Request, cluster: str, name: str):
        app_ = api._app(request, cluster, name)
        return app_, api._app_dict(request, app_)

    @app.get("/about", include_in_schema=False)
    async def about(request: Request, cluster: str = "") -> HTMLResponse:
        names, notifier = _clusters(request, cluster), request.app.state.notifier
        states = [a.state for a in api._cache(request).apps(names)]
        return _page(
            request,
            "about.html",
            "about",
            cluster,
            clusters=names,
            apps_total=len(states),
            apps_off=states.count(AppState.OFF),
            started_at=started_at,
            # the name of a target and its errors are for the one who configures them
            targets=[(t, notifier.status.get(t.name)) for t in notifier.settings.targets] if login.can("settings") else [],
            show_targets=login.can("settings"),
            components=[("Python", platform.python_version()), ("FastAPI", fastapi.__version__)],
        )

    @app.get("/administration", include_in_schema=False)  # needs `settings`, its Logs tab `logs` (login.py)
    async def administration_page(request: Request, cluster: str = "", tab: str = "") -> HTMLResponse:
        _clusters(request, cluster)
        tab = tab if tab in administration.TABS else "settings"
        context = {"tab": tab, "tabs": administration.tabs()}
        if tab == "settings":
            settings = request.app.state.settings
            context.update(sections=administration.sections(settings), settings_yaml=administration.as_yaml(settings))
        elif tab == "clusters":
            found = administration.clusters(request)
            context["clusters"] = [c for c in found if cluster in ("", c["name"])]
        elif tab == "logs":
            settings = request.app.state.settings
            lowest = LEVELS.index(settings.logs.level.upper())
            context.update(lines=administration.log_lines(request), levels=LEVELS[lowest:], kept=KEPT)
        else:
            context.update(api_keys=administration.api_keys(request), mcp=administration.mcp(request))
        return _page(request, "administration.html", "administration", cluster, **context)

    @app.get("/api/logs/lines", include_in_schema=False)
    async def log_lines(request: Request, after: int = 0) -> HTMLResponse:
        """The new lines of the Logs tab, as the page shows them."""
        lines = administration.log_lines(request, after)
        return templates.TemplateResponse(request, "_log_lines.html", {"lines": lines})

    @app.get("/apps/{cluster}/{name}", include_in_schema=False)
    async def detail(request: Request, cluster: str, name: str) -> HTMLResponse:
        found, data = _found(request, cluster, name)
        steps, blockers = await request.app.state.actions.plan(found, "start" if found.state == AppState.OFF else "stop")
        store = request.app.state.history
        entries = await asyncio.to_thread(store.list, cluster, name) if store is not None else []
        pods = api._cache(request).pods(cluster, name)
        context = {"app": data, "steps": steps, "blockers": blockers, "pods": pods, "entries": entries[:10]}
        context["empty_dirs"] = empty_dirs(api._cache(request).workload_objects(found))
        context["planned"] = api.planned(request, found)
        return templates.TemplateResponse(request, "_app_detail.html", context)
