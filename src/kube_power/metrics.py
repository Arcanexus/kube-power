"""Prometheus metrics, on their own port (9090), never behind the ingress.

The gauges are read from the state cache at each scrape; the counter of actions grows when an action ends.
"""

from __future__ import annotations

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest
from prometheus_client.core import GaugeMetricFamily

from kube_power.auth import Authenticator
from kube_power.config import Settings
from kube_power.model import AppState
from kube_power.state import StateCache

REGISTRY = CollectorRegistry()
ACTIONS = Counter(
    "kube_power_actions", "Stops and starts that ended, by final state", ["cluster", "app", "action", "result"], registry=REGISTRY
)
STATE_VALUES = {
    AppState.OFF: 0,
    AppState.ON: 1,
    AppState.STOPPING: 2,
    AppState.STARTING: 2,
    AppState.INTERRUPTED: 2,  # an action left unfinished
    AppState.ERROR: 3,
}


def state_value(state: AppState) -> int:
    return STATE_VALUES[state]


class MetricsCollector:
    def __init__(self, cache: StateCache):
        self.cache = cache

    def collect(self):
        state = GaugeMetricFamily(
            "kube_power_app_state", "State of an app: 0 off, 1 on, 2 in progress, 3 error", labels=["cluster", "app"]
        )
        memory = GaugeMetricFamily(
            "kube_power_freed_memory_bytes", "Memory requests freed by the apps that are off", labels=["cluster"]
        )
        cpu = GaugeMetricFamily("kube_power_freed_cpu_cores", "CPU requests freed by the apps that are off", labels=["cluster"])
        reachable = GaugeMetricFamily("kube_power_cluster_reachable", "1 when the cluster answers", labels=["cluster"])
        for cluster in self.cache.clusters():
            freed_cpu, freed_mem = 0.0, 0
            for app in self.cache.apps([cluster]):
                state.add_metric([cluster, app.name], state_value(app.state))
                if app.state == AppState.OFF:
                    resources = self.cache.resources(cluster, app.name)
                    freed_cpu, freed_mem = freed_cpu + resources.cpu_request, freed_mem + resources.mem_request
            memory.add_metric([cluster], freed_mem)
            cpu.add_metric([cluster], freed_cpu)
            reachable.add_metric([cluster], 1 if self.cache.reachable(cluster)[0] else 0)
        yield from (state, memory, cpu, reachable)


def metrics_app(settings: Settings, cache: StateCache, auth: Authenticator | None = None) -> FastAPI:
    """The app of the metrics port. With auth.metricsPublic false, the Basic auth of a local account."""
    registry = CollectorRegistry()
    registry.register(MetricsCollector(cache))
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    from kube_power.web.login import TOO_MANY, basic_user  # here: the web modules import this one

    protected = settings.auth.enabled and not settings.auth.metrics_public

    @app.get("/metrics")
    async def metrics(request: Request) -> Response:
        if protected:
            user, blocked = await basic_user(request, auth) if auth else (None, False)
            if blocked:
                return Response(TOO_MANY + "\n", 429)
            if user is None:
                return Response("login required\n", 401, {"WWW-Authenticate": 'Basic realm="kube-power"'})
        body = generate_latest(registry) + generate_latest(REGISTRY)
        return Response(body, media_type=CONTENT_TYPE_LATEST)

    return app
