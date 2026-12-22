"""JSON API and live events (SSE).

Every handler only shows and acts on the clusters the user sees (User.sees): an invisible cluster answers 403
and never appears in a list or in the event stream. Stop and start answer 202 at once; the action runs in the
background in this process (StateCache.running), its progress comes back through the watches and the events.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from kube_power import annotations as ann
from kube_power.classify import Step, blockers, start_plan, stop_plan
from kube_power.config import OperatorRecipe
from kube_power.metrics import ACTIONS
from kube_power.model import App, AppState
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


@router.get("/api/clusters/{cluster}/nodes")
async def nodes(request: Request, cluster: str) -> list[dict]:
    _visible(request, cluster)
    return [n.as_dict() for n in _cache(request).node_usage(cluster)]


async def _job_pods(request: Request, app: App, recipe: OperatorRecipe | None) -> list[dict]:
    """The pods of the recipe's running jobs, read live: the cached pods are up to 30 s old, and a job started
    since must still refuse the stop. Raises when the cluster cannot tell."""
    if recipe is None or not recipe.block_if_pods:
        return []
    ops = _cache(request).ops(app.cluster)
    pods: list[dict] = []
    for namespace in recipe.namespaces:
        pods += await asyncio.to_thread(ops.list_pods, namespace, recipe.block_if_pods)
    return pods


async def _plan(request: Request, app: App, action: str) -> tuple[list[Step], list[str]]:
    """The steps of the action and why it is refused now (empty: allowed)."""
    cache, settings = _cache(request), request.app.state.settings
    # an app that is not on may always start (it may have become protected or unstoppable since its stop)
    if not app.switchable and (action == "stop" or app.state == AppState.ON):
        return [], [f"{app.name} has no switch ({app.kind.value}: {app.reason})"]
    if (app.cluster, app.name) in cache.running:
        return [], ["an action is already running"]
    recipe = settings.operators.get(app.name)
    if action != "stop":
        if not cache.listed(app.cluster):
            return [], ["the workloads of the cluster are not read yet: their saved values are unknown"]
        return start_plan(app, recipe), []
    try:
        pods = await _job_pods(request, app, recipe)
    except Exception as exc:  # noqa: BLE001 - never stop a platform that may be running a job
        log.warning("%s/%s: cannot check the running jobs: %s", app.cluster, app.name, exc)
        return stop_plan(app, recipe), [f"cannot check the running jobs: {exc}"]
    return stop_plan(app, recipe), blockers(app, pods, recipe)


@router.get("/api/clusters/{cluster}/apps/{name}/plan")
async def plan(request: Request, cluster: str, name: str) -> dict:
    """What a click does: stop for an app that runs, start for an app that is off."""
    app = _app(request, cluster, name)
    steps, blocked = await _plan(request, app, "start" if app.state == AppState.OFF else "stop")
    resources = _cache(request).resources(cluster, name)
    return {
        "steps": [_step_dict(s) for s in steps],
        "freedCpu": resources.cpu_request,
        "freedMem": resources.mem_request,
        "blockers": blocked,
    }


async def _run(request: Request, app: App, action: str, steps: list[Step], user: str, timeout: int, freed) -> None:
    cache = _cache(request)
    key = (app.cluster, app.name)
    try:
        executor = request.app.state.executor(cache.ops(app.cluster))
        result = await executor.run(app, steps, user, timeout, freed)
        ACTIONS.labels(app.cluster, app.name, action, AppState(result).value).inc()
    except Exception:
        log.exception("%s/%s: the action failed", app.cluster, app.name)
    finally:
        # the Application as the action left it, so that the end of `running` never shows "interrupted"
        try:
            application = await asyncio.to_thread(cache.ops(app.cluster).get_application, app.name)
            cache.apply(app.cluster, "Application", "MODIFIED", application)
        except Exception as exc:  # noqa: BLE001 - the watch brings it anyway
            log.debug("%s/%s: no fresh Application after the action: %s", app.cluster, app.name, exc)
        cache.running.pop(key, None)
        cache.rebuild(app.cluster)


async def _act(request: Request, cluster: str, name: str, action: str) -> JSONResponse:
    app = _app(request, cluster, name)
    steps, blocked = await _plan(request, app, action)
    if blocked:
        return JSONResponse({"error": "; ".join(blocked)}, 409)
    cache, settings = _cache(request), request.app.state.settings
    user = login.current_user()
    username = user.name if user else "anonymous"
    stopping = action == "stop"
    timeout = settings.timeouts.stop if stopping else settings.timeouts.start
    freed = None
    if stopping:
        resources = cache.resources(cluster, name)
        freed = (resources.cpu_request, resources.mem_request, resources.mem_used)
    state = AppState.STOPPING if stopping else AppState.STARTING
    cache.running[(cluster, name)] = state
    cache.rebuild(cluster)
    log.info("%s %s/%s", action, cluster, name, extra={"user": username, "event": "request"})
    task = asyncio.create_task(_run(request, app, action, steps, username, timeout, freed))
    tasks: set = request.app.state.tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return JSONResponse({"state": state.value}, 202)


@router.post("/api/clusters/{cluster}/apps/{name}/stop")
async def stop(request: Request, cluster: str, name: str) -> JSONResponse:
    return await _act(request, cluster, name, "stop")


@router.post("/api/clusters/{cluster}/apps/{name}/start")
async def start(request: Request, cluster: str, name: str) -> JSONResponse:
    return await _act(request, cluster, name, "start")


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
