"""Live state of the apps of every cluster, and its fan-out to browsers.

One watch loop per cluster and kind (Applications, Deployments, StatefulSets, CronJobs) keeps an in-memory
copy of the objects; the apps are rebuilt from it on each change. Only a change of an app's state (on,
stopping, off, starting, error, interrupted) is pushed to the browsers; pods are read every 30 seconds.
Nothing is stored outside the clusters: a restarted kube-power rebuilds everything from them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

from kubernetes import client, watch

from kube_power.clusters import Cluster, ClusterRegistry, application_selector
from kube_power.config import Settings
from kube_power.inventory import WORKLOAD_KINDS, build_app, by_key, pods_of, workloads_of
from kube_power.kubeops import ARGO_GROUP, ARGO_PLURAL, ARGO_VERSION, KubeOps, KubernetesOps, explain
from kube_power.model import App, AppState
from kube_power.placement import Placement, free_nodes, place, pods_to_start
from kube_power.resources import (
    NodeUsage,
    PrometheusClient,
    Resources,
    _sync_metrics,
    app_resources,
    node_usage,
    pod_patterns,
    sync_node_metrics,
)

log = logging.getLogger(__name__)

KINDS = ("Application", *WORKLOAD_KINDS)
PODS_INTERVAL = 30  # seconds between two reads of the pods (counts)
METRICS_INTERVAL = 15  # metrics-server
PROMETHEUS_INTERVAL = 300  # 7-day peaks
SAME_ERROR = 600.0  # seconds without a second line for the same error of a cluster
BACKOFF_MIN, BACKOFF_MAX = 1, 30
WATCH_TIMEOUT = 300  # a watch is reopened after this many seconds


class ClusterSource(Protocol):
    def list(self, kind: str) -> tuple[list[dict], str]: ...

    def watch(self, kind: str, resource_version: str) -> Iterator[tuple[str, dict]]: ...

    def pods(self) -> list[dict]: ...

    def nodes(self) -> list[dict]: ...

    def metrics(self, namespaces: list[str]) -> dict[tuple[str, str], tuple[float, int]]: ...

    def node_metrics(self) -> dict[str, tuple[float, int]]: ...

    def prometheus(self) -> PrometheusClient | None: ...

    def ops(self) -> KubeOps: ...


def _read(function: Callable, *args) -> dict:
    """The answer of a list as Kubernetes sends it. The client would build an object for each field of each pod, only to
    be made a dict again: fifteen times slower, and it holds back the pages meanwhile."""
    response = function(*args, _preload_content=False)
    if not 200 <= response.status <= 299:
        raise client.ApiException(http_resp=response)
    return json.loads(response.data)


def _light(obj: dict) -> dict:
    """Without managedFields, often the biggest part of an object: who wrote which field, never used here."""
    (obj.get("metadata") or {}).pop("managedFields", None)
    return obj


class KubernetesSource:
    """A cluster's objects through the Kubernetes API: Applications from the cluster holding them (filtered
    on their destination), everything else from the cluster itself."""

    def __init__(self, cluster: Cluster, registry: ClusterRegistry):
        self.cluster = cluster
        self.app_api, self.app_namespace = registry.argocd_client(cluster)
        self.api = cluster.api_client

    def _list_function(self, kind: str) -> tuple[Callable, tuple]:
        if kind == "Application":
            api = client.CustomObjectsApi(self.app_api)
            return api.list_namespaced_custom_object, (ARGO_GROUP, ARGO_VERSION, self.app_namespace, ARGO_PLURAL)
        apps, batch = client.AppsV1Api(self.api), client.BatchV1Api(self.api)
        return {
            "Deployment": apps.list_deployment_for_all_namespaces,
            "StatefulSet": apps.list_stateful_set_for_all_namespaces,
            "CronJob": batch.list_cron_job_for_all_namespaces,
        }[kind], ()

    @staticmethod
    def _dict(kind: str, obj: dict) -> dict:
        return _light(obj) | {"kind": kind}  # items of a list have no kind

    def list(self, kind: str) -> tuple[list[dict], str]:
        function, args = self._list_function(kind)
        result = _read(function, *args)
        version = (result.get("metadata") or {}).get("resourceVersion", "")
        return [self._dict(kind, i) for i in result.get("items") or []], version

    def watch(self, kind: str, resource_version: str) -> Iterator[tuple[str, dict]]:
        function, args = self._list_function(kind)
        for event in watch.Watch(return_type="object").stream(
            function, *args, resource_version=resource_version, timeout_seconds=WATCH_TIMEOUT
        ):
            yield event["type"], self._dict(kind, event["object"])

    def pods(self) -> list[dict]:
        return [_light(p) for p in _read(client.CoreV1Api(self.api).list_pod_for_all_namespaces).get("items") or []]

    def nodes(self) -> list[dict]:
        return [_light(n) for n in _read(client.CoreV1Api(self.api).list_node).get("items") or []]

    def metrics(self, namespaces: list[str]) -> dict[tuple[str, str], tuple[float, int]]:
        return _sync_metrics(self.api, namespaces)

    def node_metrics(self) -> dict[str, tuple[float, int]]:
        return sync_node_metrics(self.api)

    def prometheus(self) -> PrometheusClient | None:
        settings = self.cluster.prometheus
        return PrometheusClient(settings, self.cluster.name) if settings.url else None

    def ops(self) -> KubeOps:
        return KubernetesOps(self.app_api, self.app_namespace, self.api)


class EventHub:
    """Fan-out of state events to the browsers (SSE), each subscriber seeing only the clusters it may see."""

    def __init__(self, queue_size: int = 100):
        self.queue_size = queue_size
        self._subscribers: dict[asyncio.Queue, Callable[[str], bool]] = {}

    def subscribe(self, visible: Callable[[str], bool]) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(self.queue_size)
        self._subscribers[queue] = visible
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.pop(queue, None)

    def publish(self, event: dict) -> None:
        for queue, visible in list(self._subscribers.items()):
            if visible(event.get("cluster", "")):
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:  # a slow browser: it refetches every 30 s anyway
                    pass


@dataclass
class ClusterStore:
    objects: dict[str, dict[tuple[str, str], dict]] = field(default_factory=lambda: {k: {} for k in KINDS})
    pods: list[dict] = field(default_factory=list)
    nodes: list[dict] = field(default_factory=list)
    apps: dict[str, App] = field(default_factory=dict)
    pods_by_app: dict[str, list[dict]] = field(default_factory=dict)
    usage: dict[tuple[str, str], tuple[float, int]] = field(default_factory=dict)  # metrics-server, by pod
    node_metrics: dict[str, tuple[float, int]] = field(default_factory=dict)  # metrics-server, by node
    rss: dict[tuple[str, str], int] | None = None  # Prometheus, by pod; None: the cluster has no Prometheus
    peaks: dict[str, tuple[float | None, int | None]] = field(default_factory=dict)  # Prometheus, by app
    reachable: bool = False
    error: str = "not read yet"
    down_logged: tuple[str, float] | None = None  # the last error logged and when, until the cluster answers again
    last_down: tuple[str, float] = ("", 0.0)  # the same, kept after it answers
    metrics_down: bool = False  # metrics-server does not answer, logged
    listed_kinds: set[str] = field(default_factory=set)  # kinds with one successful list

    @property
    def listed(self) -> bool:
        """Every kind listed once: the Applications and the workloads that carry the saved values."""
        return self.listed_kinds >= set(KINDS)


def _key(obj: dict) -> tuple[str, str]:
    meta = obj.get("metadata") or {}
    return meta.get("namespace", ""), meta.get("name", "")


def _state_tuple(app: App) -> tuple:
    return (app.state, app.by, app.at, app.error)


class StateCache:
    def __init__(
        self,
        registry: ClusterRegistry,
        settings: Settings,
        hub: EventHub,
        source_factory: Callable[[Cluster, ClusterRegistry], ClusterSource] = KubernetesSource,
    ):
        self.registry, self.settings, self.hub = registry, settings, hub
        self.source_factory = source_factory
        self.sources: dict[str, ClusterSource] = {}
        self.selectors: dict[str, Callable[[dict], bool]] = {}
        self.stores: dict[str, ClusterStore] = {}
        # Actions running in this process, (cluster, app) -> stopping or starting: the state the app shows
        # meanwhile, before and after the annotations of the action come back through the watch.
        self.running: dict[tuple[str, str], AppState] = {}
        self.sleep = asyncio.sleep

    # --- setup ------------------------------------------------------------------------------------
    def attach(self) -> None:
        """Discover the clusters and open a source for each (blocking: called in a thread or at startup)."""
        for cluster in self.registry.clusters():
            if cluster.name in self.sources:
                continue
            store = self.stores.setdefault(cluster.name, ClusterStore())
            try:
                self.sources[cluster.name] = self.source_factory(cluster, self.registry)
                self.selectors[cluster.name] = application_selector(cluster)
            except Exception as exc:  # noqa: BLE001 - e.g. argocd.cluster unknown: shown on the cluster
                store.reachable, store.error = False, str(exc)
                log.warning("cluster %s not used: %s", cluster.name, exc, extra={"cluster": cluster.name})

    # --- reads ------------------------------------------------------------------------------------
    def clusters(self) -> list[str]:
        return list(self.stores)

    def apps(self, clusters: Iterable[str] | None = None) -> list[App]:
        names = self.stores if clusters is None else [c for c in clusters if c in self.stores]
        return [app for name in names for app in self.stores[name].apps.values()]

    def get(self, cluster: str, name: str) -> App | None:
        store = self.stores.get(cluster)
        return store.apps.get(name) if store else None

    def pods(self, cluster: str, name: str) -> list[dict]:
        store = self.stores.get(cluster)
        return list(store.pods_by_app.get(name, [])) if store else []

    def all_pods(self, cluster: str) -> list[dict]:
        store = self.stores.get(cluster)
        return list(store.pods) if store else []

    def nodes(self, cluster: str) -> list[dict]:
        store = self.stores.get(cluster)
        return list(store.nodes) if store else []

    def resources(self, cluster: str, name: str) -> Resources:
        store, app = self.stores[cluster], self.stores[cluster].apps[name]
        application = self.application(cluster, name) or {}
        annotations = (application.get("metadata") or {}).get("annotations") or {}
        peaks = store.peaks.get(name, (None, None))
        return app_resources(app, store.pods_by_app.get(name, []), store.usage, peaks, annotations, store.rss)

    def node_usage(self, cluster: str) -> list[NodeUsage]:
        store = self.stores[cluster]
        owner = {id(p): name for name, pods in store.pods_by_app.items() for p in pods}
        memory = store.rss if store.rss is not None else {pod: used for pod, (_, used) in store.usage.items()}
        pool_labels = self.settings.clusters.node_pool_labels
        return node_usage(store.nodes, store.pods, lambda p: owner.get(id(p)), pool_labels, store.node_metrics, memory)

    def placements(self, cluster: str) -> dict[str, Placement]:
        """Where the pods of each app that is off could go. An app without a known pod (its operator creates its
        workloads again) counts as one pod of the requests saved at the stop."""
        store = self.stores[cluster]
        nodes, found = free_nodes(store.nodes, store.pods), {}
        for name, app in store.apps.items():
            if app.state != AppState.OFF:
                continue
            pods = pods_to_start(app, store.objects)
            if not pods:
                r = self.resources(cluster, name)
                requests = {"cpu": r.cpu_request, "memory": r.mem_request}
                pods = [{"metadata": {}, "spec": {"containers": [{"resources": {"requests": requests}}]}}]
            found[name] = place(pods, nodes)
        return found

    def application(self, cluster: str, name: str) -> dict | None:
        store = self.stores.get(cluster)
        app = store.apps.get(name) if store else None
        return store.objects["Application"].get((app.namespace, name)) if app else None

    def workload_objects(self, app: App) -> list[dict]:
        """The Kubernetes objects of the workloads of an app."""
        objects = self.stores[app.cluster].objects
        found = (objects.get(w.kind, {}).get((w.namespace, w.name)) for w in app.workloads)
        return [o for o in found if o is not None]

    def listed(self, cluster: str) -> bool:
        store = self.stores.get(cluster)
        return store is not None and store.listed

    def reachable(self, cluster: str) -> tuple[bool, str]:
        store = self.stores[cluster]
        return store.reachable, "" if store.reachable else store.error

    def ready(self) -> bool:
        """Every cluster had one successful list of its Applications and workloads."""
        return bool(self.stores) and all(s.listed for s in self.stores.values())

    def ops(self, cluster: str) -> KubeOps:
        return self.sources[cluster].ops()

    # --- writes (event loop only) -----------------------------------------------------------------
    def mark_down(self, cluster: str, exc: BaseException) -> None:
        store = self.stores[cluster]
        store.reachable, store.error = False, explain(exc)
        # once per outage, and not at each turn when only some of the requests fail: the same error is quiet for a while
        kind, now = f"{type(exc).__name__} {getattr(exc, 'status', '')}", time.monotonic()
        if store.down_logged is None and (store.last_down[0] != kind or now - store.last_down[1] > SAME_ERROR):
            log.warning("cluster %s unreachable: %s", cluster, store.error, extra={"cluster": cluster})
            store.down_logged = store.last_down = (kind, now)

    def _mark_up(self, cluster: str) -> None:
        store = self.stores[cluster]
        store.reachable, store.error = True, ""
        if store.down_logged is not None:
            store.down_logged = None
            log.info("cluster %s answers again", cluster, extra={"cluster": cluster})

    def _metrics_answer(self, cluster: str, error: str = "") -> None:
        """metrics-server is optional: said once when it does not answer (but the cluster does), once when it is back."""
        store = self.stores[cluster]
        if error and store.reachable and not store.metrics_down:
            text = "cluster %s: metrics-server unavailable, no current CPU nor memory from it: %s"
            log.warning(text, cluster, error, extra={"cluster": cluster})
            store.metrics_down = True
        elif store.metrics_down and not error:
            log.info("cluster %s: metrics-server answers again", cluster, extra={"cluster": cluster})
            store.metrics_down = False

    def _replace(self, cluster: str, kind: str, items: list[dict]) -> None:
        store = self.stores[cluster]
        if kind == "Application":
            items = [i for i in items if self.selectors[cluster](i)]
        store.objects[kind] = {_key(i): i for i in items}
        first = not store.listed
        store.listed_kinds.add(kind)
        self._mark_up(cluster)
        self._rebuild(cluster)
        if first and store.listed:
            apps = store.apps.values()
            off, fixed = sum(a.state == AppState.OFF for a in apps), sum(not a.switchable for a in apps)
            text = "cluster %s read: %d application(s), %d off, %d without a switch"
            log.info(text, cluster, len(apps), off, fixed, extra={"cluster": cluster})

    def resync(self, cluster: str) -> None:
        """List every kind and the pods again (blocking)."""
        source = self.sources[cluster]
        for kind in KINDS:
            items, _ = source.list(kind)
            self._replace(cluster, kind, items)
        self._set_pods(cluster, source.pods())

    def apply(self, cluster: str, kind: str, event_type: str, obj: dict) -> None:
        """A watch event."""
        if event_type not in ("ADDED", "MODIFIED", "DELETED"):
            return
        store = self.stores[cluster]
        if kind == "Application" and not self.selectors[cluster](obj):
            return
        if event_type == "DELETED":
            store.objects[kind].pop(_key(obj), None)
        else:
            store.objects[kind][_key(obj)] = obj
        self._mark_up(cluster)
        self._rebuild(cluster)

    def _set_pods(self, cluster: str, pods: list[dict]) -> None:
        store = self.stores[cluster]
        store.pods = pods
        self._mark_up(cluster)
        self._rebuild(cluster)

    def refresh_pods(self, cluster: str) -> None:
        self._set_pods(cluster, self.sources[cluster].pods())

    async def reread_pods(self, cluster: str) -> None:
        """refresh_pods from the event loop, which only the read leaves."""
        self._set_pods(cluster, await asyncio.to_thread(self.sources[cluster].pods))

    def _rebuild(self, cluster: str) -> None:
        """Apps of a cluster from its objects; state events for the apps whose state changed."""
        store = self.stores[cluster]
        workloads = by_key(o for kind in WORKLOAD_KINDS for o in store.objects[kind].values())
        pods_in: dict[str, list[dict]] = {}
        for pod in store.pods:
            pods_in.setdefault(_key(pod)[0], []).append(pod)
        apps: dict[str, App] = {}
        pods_by_app: dict[str, list[dict]] = {}
        for application in store.objects["Application"].values():
            name = (application.get("metadata") or {}).get("name", "")
            app_workloads = workloads_of(application, workloads, self.settings.operators.get(name))
            app = build_app(cluster, application, app_workloads, self.settings)
            if (action := self.running.get((cluster, name))) is not None:
                app.state = action
            elif app.state in (AppState.STOPPING, AppState.STARTING):
                app.state = AppState.INTERRUPTED
            apps[name] = app
            namespaces = dict.fromkeys(w.namespace for w in app_workloads)
            pods_by_app[name] = pods_of(app_workloads, [p for n in namespaces for p in pods_in.get(n, ())])
        old, store.apps, store.pods_by_app = store.apps, apps, pods_by_app
        for name, app in apps.items():
            if name not in old or _state_tuple(old[name]) != _state_tuple(app):
                self.hub.publish(self.state_event(app))
                if app.state == AppState.INTERRUPTED:
                    text = "%s/%s: the last action was interrupted, stop or start it again"
                    log.warning(text, cluster, name, extra={"cluster": cluster, "app": name})
        for name in old.keys() - apps.keys():
            self.hub.publish({"type": "removed", "cluster": cluster, "app": name})

    @staticmethod
    def state_event(app: App) -> dict:
        return {
            "type": "state",
            "cluster": app.cluster,
            "app": app.name,
            "state": app.state.value,
            "by": app.by,
            "at": app.at,
            "error": app.error,
        }

    def rebuild(self, cluster: str) -> None:
        """Recompute after a change of `running` (an action started or ended)."""
        if cluster in self.stores:
            self._rebuild(cluster)

    # --- loops ------------------------------------------------------------------------------------
    def _watch_once(self, loop: asyncio.AbstractEventLoop, cluster: str, kind: str) -> None:
        source = self.sources[cluster]
        items, version = source.list(kind)
        loop.call_soon_threadsafe(self._replace, cluster, kind, items)
        for event_type, obj in source.watch(kind, version):
            loop.call_soon_threadsafe(self.apply, cluster, kind, event_type, obj)

    async def watch_loop(self, cluster: str, kind: str) -> None:
        """List, then watch; the stream ends every few minutes and is reopened. On an error the cluster is
        marked unreachable and the loop retries with a backoff of 1 s to 30 s."""
        loop = asyncio.get_running_loop()
        delay = BACKOFF_MIN
        while True:
            try:
                await asyncio.to_thread(self._watch_once, loop, cluster, kind)
                delay = BACKOFF_MIN
            except Exception as exc:  # noqa: BLE001 - one cluster down must not stop the others
                self.mark_down(cluster, exc)
                await self.sleep(delay)
                delay = min(delay * 2, BACKOFF_MAX)
                continue
            await self.sleep(BACKOFF_MIN)

    async def refresh_loop(self, cluster: str) -> None:
        """The pods (counts) and nodes every 30 seconds."""
        source = self.sources[cluster]
        while True:
            try:
                pods, nodes = await asyncio.gather(asyncio.to_thread(source.pods), asyncio.to_thread(source.nodes))
                self.stores[cluster].nodes = nodes
                self._set_pods(cluster, pods)
            except Exception as exc:  # noqa: BLE001
                self.mark_down(cluster, exc)
            await self.sleep(PODS_INTERVAL)

    def _namespaces(self, cluster: str) -> list[str]:
        return sorted({w.namespace for app in self.stores[cluster].apps.values() for w in app.workloads})

    async def metrics_loop(self, cluster: str) -> None:
        """Current CPU and memory every 15 seconds (metrics-server, optional: nothing shown without it)."""
        source = self.sources[cluster]
        while True:
            try:
                self.stores[cluster].usage = await asyncio.to_thread(source.metrics, self._namespaces(cluster))
            except Exception as exc:  # noqa: BLE001 - metrics-server is optional
                self._metrics_answer(cluster, explain(exc))
                self.stores[cluster].usage = {}
            else:
                self._metrics_answer(cluster)
            try:
                self.stores[cluster].node_metrics = await asyncio.to_thread(source.node_metrics)
            except Exception as exc:  # noqa: BLE001
                log.debug("cluster %s: no metrics of the nodes: %s", cluster, exc)
                self.stores[cluster].node_metrics = {}
            await self.sleep(METRICS_INTERVAL)

    async def rss_loop(self, cluster: str) -> None:
        """Current RSS memory every 15 seconds, when the cluster has a Prometheus (else metrics-server's memory)."""
        prometheus = self.sources[cluster].prometheus()
        if prometheus is None:
            return
        store = self.stores[cluster]
        store.rss = {}
        while True:
            store.rss = await prometheus.rss(self._namespaces(cluster))
            await self.sleep(METRICS_INTERVAL)

    async def prometheus_loop(self, cluster: str) -> None:
        """7-day peaks of every app every 5 minutes, when the cluster has a Prometheus."""
        prometheus = self.sources[cluster].prometheus()
        if prometheus is None:
            return
        while True:
            store = self.stores[cluster]
            for name, app in list(store.apps.items()):
                namespaces = sorted({w.namespace for w in app.workloads})
                store.peaks[name] = await prometheus.peaks(namespaces, pod_patterns(app.workloads))
            await self.sleep(PROMETHEUS_INTERVAL)

    async def run(self) -> None:
        """Every loop of every cluster, until cancelled."""
        tasks = [self.watch_loop(c, kind) for c in self.sources for kind in KINDS]
        loops = (self.refresh_loop, self.metrics_loop, self.rss_loop, self.prometheus_loop)
        tasks += [loop(c) for c in self.sources for loop in loops]
        await asyncio.gather(*tasks)
