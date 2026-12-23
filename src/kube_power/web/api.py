"""JSON API and live events (SSE).

Every handler only shows and acts on the clusters the user sees (User.sees): an invisible cluster answers 403
and never appears in a list or in the event stream. Stop and start answer 202 at once; the action runs in the
background in this process (actions.py), its progress comes back through the watches and the events.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from fnmatch import fnmatchcase

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from kube_power import annotations as ann
from kube_power.actions import BUSY
from kube_power.classify import Step
from kube_power.config import ScheduleRule
from kube_power.model import App, AppState
from kube_power.schedule import USER, acts_on, stamp, upcoming
from kube_power.state import EventHub, StateCache
from kube_power.web import login

log = logging.getLogger(__name__)
router = APIRouter()
PING_INTERVAL = 15.0  # seconds between two comments of an idle event stream (proxies close silent ones)
RETRY = {AppState.STOPPING.value: "stop", AppState.STARTING.value: "start"}


def _cache(request: Request) -> StateCache:
    return request.app.state.cache


def _visible(request: Request, cluster: str) -> None:
    """403 for a cluster the user does not see (known or not: its existence is not told), 404 for an unknown one."""
    if not login.sees(cluster):
        raise HTTPException(403, f"cluster {cluster} not visible")
    if cluster not in _cache(request).stores:
        raise HTTPException(404, f"unknown cluster {cluster}")


def _app(request: Request, cluster: str, name: str) -> App:
    _visible(request, cluster)
    app = _cache(request).get(cluster, name)
    if app is None:
        raise HTTPException(404, f"unknown app {name} on {cluster}")
    return app


def argocd_url(request: Request, cluster: str, name: str) -> str:
    location = _cache(request).registry.get(cluster)
    if location is None or not location.argocd.url:
        return ""
    return f"{location.argocd.url.rstrip('/')}/applications/{location.argocd.namespace}/{name}"


def _app_dict(request: Request, app: App) -> dict:
    cache = _cache(request)
    application = cache.application(app.cluster, app.name) or {}
    saved = ((application.get("metadata") or {}).get("annotations") or {}).get(ann.STATE, "")
    return {
        "cluster": app.cluster,
        "name": app.name,
        "namespace": app.namespace,
        "namespaces": sorted({w.namespace for w in app.workloads}),  # of its workloads
        "kind": app.kind.value,
        "state": app.state.value,
        "reason": app.reason,
        "by": app.by,
        "at": app.at,
        "error": app.error,
        "category": app.category,
        "argocdUrl": argocd_url(request, app.cluster, app.name),
        "ingressUrl": app.ingress_url,
        "pendingCommits": app.pending_commits,
        "losesData": any(fnmatchcase(app.name, p) for p in request.app.state.settings.loses_data),
        # the action Retry replays for an interrupted app
        "retry": RETRY.get(saved, "") if app.state == AppState.INTERRUPTED else "",
        "resources": cache.resources(app.cluster, app.name).as_dict(),
    }


def _step_dict(step: Step) -> dict:
    target = f"{step.target.kind} {step.target.namespace}/{step.target.name}" if step.target else ""
    return {"action": step.action, "target": target, "value": step.value}


@router.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
async def readyz(request: Request, response: Response) -> dict:
    # Ready once every cluster had one successful list: the UI never shows an empty inventory.
    if _cache(request).ready():
        return {"ready": True}
    response.status_code = 503
    return {"ready": False}


@router.get("/api/apps")
async def apps(request: Request, cluster: str | None = None) -> list[dict]:
    cache = _cache(request)
    names = [c for c in cache.clusters() if login.sees(c) and (cluster is None or c == cluster)]
    found = sorted(cache.apps(names), key=lambda a: (a.cluster, a.name))
    return [_app_dict(request, a) for a in found]


@router.get("/api/clusters")
async def clusters(request: Request) -> list[dict]:
    cache = _cache(request)
    result = []
    for name in sorted(c for c in cache.clusters() if login.sees(c)):
        reachable, error = cache.reachable(name)
        nodes = cache.node_usage(name)
        off = [cache.resources(name, a.name) for a in cache.apps([name]) if a.state == AppState.OFF]
        result.append(
            {
                "name": name,
                "reachable": reachable,
                "error": error,
                "cpuAlloc": sum(n.cpu_alloc for n in nodes),
                "memAlloc": sum(n.mem_alloc for n in nodes),
                "cpuReq": sum(n.cpu_req for n in nodes),
                "memReq": sum(n.mem_req for n in nodes),
                "freedCpu": sum(r.cpu_request for r in off),
                "freedMem": sum(r.mem_request for r in off),
            }
        )
    return result


@router.get("/api/summary")
async def summary(request: Request) -> dict:
    """Counts of the clusters the user sees, flat for a home dashboard."""
    cache = _cache(request)
    names = [c for c in cache.clusters() if login.sees(c)]
    found = cache.apps(names)
    count = Counter(a.state for a in found)
    off = [cache.resources(a.cluster, a.name) for a in found if a.state == AppState.OFF]
    return {
        "apps": len(found),
        "on": count[AppState.ON],
        "off": count[AppState.OFF],
        "busy": count[AppState.STOPPING] + count[AppState.STARTING],
        "interrupted": count[AppState.INTERRUPTED],
        "error": count[AppState.ERROR],
        "freedMem": sum(r.mem_request for r in off),
        "freedCpu": sum(r.cpu_request for r in off),
        "clusters": len(names),
        "clustersUnreachable": sum(not cache.reachable(c)[0] for c in names),
    }


@router.get("/api/clusters/{cluster}/nodes")
async def nodes(request: Request, cluster: str) -> list[dict]:
    _visible(request, cluster)
    return [n.as_dict() for n in _cache(request).node_usage(cluster)]


@router.get("/api/clusters/{cluster}/apps/{name}/plan")
async def plan(request: Request, cluster: str, name: str) -> dict:
    """What a click does: stop for an app that runs, start for an app that is off."""
    app = _app(request, cluster, name)
    steps, blocked = await request.app.state.actions.plan(app, "start" if app.state == AppState.OFF else "stop")
    resources = _cache(request).resources(cluster, name)
    return {
        "steps": [_step_dict(s) for s in steps],
        "freedCpu": resources.cpu_request,
        "freedMem": resources.mem_request,
        "blockers": blocked,
    }


async def _act(request: Request, cluster: str, name: str, action: str) -> JSONResponse:
    app = _app(request, cluster, name)
    actions = request.app.state.actions
    steps, blocked = await actions.plan(app, action)
    user = login.current_user()
    username = user.name if user else "anonymous"
    if not blocked and not actions.launch(app, action, steps, username):
        blocked = [BUSY]
    if blocked:
        return JSONResponse({"error": "; ".join(blocked)}, 409)
    return JSONResponse({"state": (AppState.STOPPING if action == "stop" else AppState.STARTING).value}, 202)


@router.post("/api/clusters/{cluster}/apps/{name}/stop")
async def stop(request: Request, cluster: str, name: str) -> JSONResponse:
    return await _act(request, cluster, name, "stop")


@router.post("/api/clusters/{cluster}/apps/{name}/start")
async def start(request: Request, cluster: str, name: str) -> JSONResponse:
    return await _act(request, cluster, name, "start")


def visible_rules(request: Request) -> list[tuple[ScheduleRule, list[App]]]:
    """The schedule rules, in the order of the config, with the apps they act on. Someone limited to some clusters
    only gets the rules that act on an app they see."""
    cache = _cache(request)
    shown = [a for a in cache.apps() if login.sees(a.cluster)]
    everything = all(login.sees(c) for c in cache.clusters())
    found = []
    for rule in request.app.state.settings.schedules.rules:
        apps = sorted((a for a in shown if acts_on(rule, a)), key=lambda a: (a.cluster, a.name))
        if apps or everything:
            found.append((rule, apps))
    return found


def planned(request: Request, app: App) -> list[tuple[str, ScheduleRule]]:
    """The next time of each rule that acts on an app, the soonest first. Not the starts with force: false that will
    leave it off, because someone turned it off by hand."""
    schedules, now = request.app.state.settings.schedules, datetime.now(UTC)
    rules = [r for r in schedules.rules if not r.paused and acts_on(r, app)]
    if app.state != AppState.ON and not app.by.startswith(USER):
        rules = [r for r in rules if r.action == "stop" or r.force]
    found = [(stamp(at), r) for r in rules for at in upcoming(r, schedules.timezone, now, 1)]
    return sorted(found, key=lambda f: f[0])


@router.get("/api/schedules")
async def schedules(request: Request) -> list[dict]:
    default, now = request.app.state.settings.schedules.timezone, datetime.now(UTC)
    return [
        {
            "name": rule.name,
            "action": rule.action,
            "cron": rule.cron,
            "timezone": rule.timezone or default,
            "force": rule.force,
            "paused": rule.paused,
            "apps": [{"cluster": a.cluster, "name": a.name} for a in apps],
            "next": [] if rule.paused else [stamp(at) for at in upcoming(rule, default, now, 3)],
        }
        for rule, apps in visible_rules(request)
    ]


@router.get("/api/history")
async def history(request: Request, cluster: str | None = None, app: str | None = None, user: str | None = None) -> list[dict]:
    store = request.app.state.history
    if store is None:
        return []
    entries = await asyncio.to_thread(store.list, cluster, app, user)
    return [e.as_dict() for e in entries if login.sees(e.cluster)]


def _visibility() -> Callable[[str], bool]:
    """What the user of the request sees, kept for the whole stream (the request context is gone by then)."""
    enabled, user = login.current.get()
    if not enabled:
        return lambda cluster: True
    return lambda cluster: user is not None and user.sees(cluster)


async def event_stream(hub: EventHub, visible: Callable[[str], bool], ping: float = PING_INTERVAL) -> AsyncIterator[str]:
    queue = hub.subscribe(visible)
    try:
        yield ": connected\n\n"
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), ping)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            yield f"event: {event.get('type', 'state')}\ndata: {json.dumps(event)}\n\n"
    finally:
        hub.unsubscribe(queue)


@router.get("/api/events")
async def events(request: Request) -> StreamingResponse:
    stream = event_stream(_cache(request).hub, _visibility())
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(stream, media_type="text/event-stream", headers=headers)
