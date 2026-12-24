"""CPU and memory of the apps: what they reserve (requests), may use (limits), use now (metrics-server;
the RSS memory from Prometheus when there is one) and used at peak over 7 days (Prometheus, optional);
and how the nodes are filled (Nodes view)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx
from kubernetes import client

from kube_power import annotations as ann
from kube_power.config import PrometheusSettings
from kube_power.model import SCALED_KINDS, SUSPENDED_KIND, App, AppState, Workload

log = logging.getLogger(__name__)

_SUFFIXES = {
    "n": 1e-9, "u": 1e-6, "m": 1e-3, "": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18,
    "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "Pi": 2**50, "Ei": 2**60,
}  # fmt: skip
_QUANTITY = re.compile(r"^([+-]?[0-9.]+(?:[eE][+-]?[0-9]+)?)([a-zA-Z]*)$")
ACTIVE_PHASES = ("Pending", "Running")
FAILED_REASONS = ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError")
LOADED_RATIO = 0.8  # a node using more than 80 % of its CPU or memory is "loaded" (its requests when not measured)
PROMETHEUS_TIMEOUT = 20


def quantity(value: str | int | float | None) -> float:
    """A Kubernetes quantity: `100m` -> 0.1, `256Mi` -> 268435456, `1G` -> 1e9 (0 when empty or unknown)."""
    if value is None or value == "":
        return 0
    if isinstance(value, int | float):
        return value
    match = _QUANTITY.match(str(value).strip())
    if not match or match[2] not in _SUFFIXES:
        return 0
    number = float(match[1]) * _SUFFIXES[match[2]]
    return int(number) if match[2] and _SUFFIXES[match[2]] >= 1 and number.is_integer() else number


def active(pod: dict) -> bool:
    return (pod.get("status") or {}).get("phase") in ACTIVE_PHASES


def pod_resources(pod: dict) -> tuple[float, float, int, int]:
    """A pod's effective requests and limits: its containers, or its biggest init container when bigger."""
    spec = pod.get("spec") or {}

    def total(containers: list[dict], section: str, key: str) -> float:
        return sum(quantity(((c.get("resources") or {}).get(section) or {}).get(key)) for c in containers)

    def biggest(section: str, key: str) -> float:
        return max((total([c], section, key) for c in spec.get("initContainers") or []), default=0)

    containers = spec.get("containers") or []
    values = [max(total(containers, s, k), biggest(s, k)) for s, k in (("requests", "cpu"), ("limits", "cpu"))]
    values += [int(max(total(containers, s, k), biggest(s, k))) for s, k in (("requests", "memory"), ("limits", "memory"))]
    return values[0], values[1], values[2], values[3]


def sum_requests(pods: list[dict]) -> tuple[float, float, int, int]:
    """(CPU request, CPU limit, memory request, memory limit) of the pods still running or pending."""
    totals = [0.0, 0.0, 0, 0]
    for pod in filter(active, pods):
        for i, value in enumerate(pod_resources(pod)):
            totals[i] += value
    return totals[0], totals[1], int(totals[2]), int(totals[3])


def requests_annotation(cpu: float, mem: int, used: int | None = None) -> str:
    """What the stop frees: the requests, and the memory really used just before (`used`, when it was measured)."""
    return json.dumps({"cpu": round(cpu, 3), "mem": int(mem)} | ({} if used is None else {"used": int(used)}))


def _saved_requests(annotations: dict[str, str]) -> tuple[float, int]:
    try:
        data = json.loads(annotations.get(ann.REQUESTS, ""))
        return float(data["cpu"]), int(data["mem"])
    except (ValueError, KeyError, TypeError):
        return 0.0, 0


def _saved_used(annotations: dict[str, str]) -> int | None:
    try:
        return int(json.loads(annotations.get(ann.REQUESTS, ""))["used"])
    except (ValueError, KeyError, TypeError):
        return None


def sync_node_metrics(api: client.ApiClient) -> dict[str, tuple[float, int]]:
    """Current CPU (cores) and memory (bytes, all but the cache the kernel can drop) of each node, from metrics-server."""
    result = client.CustomObjectsApi(api).list_cluster_custom_object("metrics.k8s.io", "v1beta1", "nodes")
    usage = {i["metadata"]["name"]: i.get("usage") or {} for i in result.get("items") or []}
    return {name: (quantity(u.get("cpu")), int(quantity(u.get("memory")))) for name, u in usage.items()}


def _sync_metrics(api: client.ApiClient, namespaces: list[str]) -> dict[tuple[str, str], tuple[float, int]]:
    usage: dict[tuple[str, str], tuple[float, int]] = {}
    metrics = client.CustomObjectsApi(api)
    for namespace in namespaces:
        result = metrics.list_namespaced_custom_object("metrics.k8s.io", "v1beta1", namespace, "pods")
        for item in result.get("items") or []:
            containers = item.get("containers") or []
            cpu = sum(quantity((c.get("usage") or {}).get("cpu")) for c in containers)
            mem = int(sum(quantity((c.get("usage") or {}).get("memory")) for c in containers))
            usage[(namespace, item["metadata"]["name"])] = (cpu, mem)
    return usage


async def metrics_usage(api: client.ApiClient, namespaces: list[str]) -> dict[tuple[str, str], tuple[float, int]]:
    """Current CPU (cores) and memory (bytes) by (namespace, pod) from metrics-server; empty when unavailable."""
    try:
        return await asyncio.to_thread(_sync_metrics, api, namespaces)
    except Exception as exc:  # noqa: BLE001 - metrics-server is optional
        log.debug("metrics-server unavailable: %s", exc)
        return {}


def pod_patterns(workloads: list[Workload]) -> list[str]:
    """Regexes of the pods of these workloads over 7 days: names change with each rollout."""
    return [w.name.replace(".", "\\.") + "-.*" for w in workloads]  # names: [a-z0-9.-]


class PrometheusClient:
    """RSS memory now and 7-day peaks of CPU and memory from Prometheus (or a compatible API: Thanos, Mimir, VictoriaMetrics)."""

    def __init__(self, settings: PrometheusSettings, cluster: str, transport: httpx.AsyncBaseTransport | None = None):
        self.settings, self.cluster, self.transport = settings, cluster, transport
        self._error_logged = False

    def _headers(self) -> dict[str, str]:
        headers = dict(self.settings.headers)
        if self.settings.auth_header_file:
            headers["Authorization"] = Path(self.settings.auth_header_file).read_text().strip()
        elif self.settings.auth_header_env and (value := os.environ.get(self.settings.auth_header_env)):
            headers["Authorization"] = value
        return headers

    def _selector(self, namespaces: list[str], pods: list[str] | None = None) -> str:
        terms = [f'namespace=~"{"|".join(namespaces)}"']
        if pods:
            terms.append(f'pod=~"{"|".join(pods)}"')
        terms.append('container!=""')
        if self.settings.cluster_label:
            terms.append(f'{self.settings.cluster_label}="{self.settings.cluster_value or self.cluster}"')
        return ",".join(terms)

    async def _query(self, *queries: str) -> list[list[dict]] | None:
        """The result of each query; None on any error, logged once until Prometheus answers again."""
        results = []
        try:
            async with httpx.AsyncClient(timeout=PROMETHEUS_TIMEOUT, headers=self._headers(), transport=self.transport) as http:
                for query in queries:
                    response = await http.get(f"{self.settings.url.rstrip('/')}/api/v1/query", params={"query": query})
                    response.raise_for_status()
                    results.append(response.json()["data"]["result"])
        except Exception as exc:  # noqa: BLE001 - Prometheus is optional: no used memory nor peaks, the rest works
            if not self._error_logged:
                log.warning(
                    "cluster %s: Prometheus %s unavailable, no used memory nor 7-day peaks: %s",
                    self.cluster, self.settings.url, exc, extra={"cluster": self.cluster},
                )  # fmt: skip
                self._error_logged = True
            return None
        if self._error_logged:
            log.info("cluster %s: Prometheus answers again", self.cluster, extra={"cluster": self.cluster})
        self._error_logged = False
        return results

    async def rss(self, namespaces: list[str]) -> dict[tuple[str, str], int]:
        """Current RSS memory (bytes) by (namespace, pod); empty on any error or without data."""
        if not namespaces:
            return {}
        results = await self._query(f"sum by (namespace, pod) (container_memory_rss{{{self._selector(namespaces)}}})")
        series = results[0] if results else []
        return {(s["metric"]["namespace"], s["metric"]["pod"]): int(float(s["value"][1])) for s in series}

    async def peaks(self, namespaces: list[str], pods: list[str]) -> tuple[float | None, int | None]:
        """(peak CPU in cores, peak memory in bytes) over 7 days; (None, None) on any error or without data."""
        if not namespaces or not pods:
            return None, None
        selector = self._selector(namespaces, pods)
        cpu_query = f"max_over_time(sum(rate(container_cpu_usage_seconds_total{{{selector}}}[5m]))[7d:5m])"
        mem_query = f"max_over_time(sum(container_memory_rss{{{selector}}})[7d:5m])"
        results = await self._query(cpu_query, mem_query)
        cpu, mem = (float(r[0]["value"][1]) if r else None for r in results or ([], []))
        return cpu, None if mem is None else int(mem)


@dataclass
class Resources:
    """CPU in cores, memory in bytes. Used and peak values are None when their source is unavailable."""

    cpu_request: float = 0.0
    cpu_limit: float = 0.0
    mem_request: int = 0
    mem_limit: int = 0
    cpu_used: float | None = None
    mem_used: int | None = None
    cpu_peak_7d: float | None = None
    mem_peak_7d: int | None = None
    mem_used_before: int | None = None  # of an app that is off: used just before its stop
    pods_ready: int = 0
    pods_expected: int = 0
    pods_failed: int = 0
    jobs_running: int = 0
    cronjobs_active: int = 0
    cronjobs_suspended: int = 0

    def as_dict(self) -> dict:
        """camelCase keys, as the API returns them."""
        return {re.sub(r"_(\w)", lambda m: m[1].upper(), k): v for k, v in asdict(self).items()}


def empty_dirs(objects: list[dict]) -> list[dict]:
    """The emptyDir volumes in the pod templates of workloads: what a stop empties, known even while the app is off."""
    found = []
    for obj in objects:
        spec = obj.get("spec") or {}
        if obj.get("kind") == "CronJob":
            spec = (spec.get("jobTemplate") or {}).get("spec") or {}
        pod = (spec.get("template") or {}).get("spec") or {}
        containers = [*(pod.get("initContainers") or []), *(pod.get("containers") or [])]
        for volume in pod.get("volumes") or []:
            if volume.get("emptyDir") is None:
                continue
            mounts = [m for c in containers for m in c.get("volumeMounts") or [] if m.get("name") == volume["name"]]
            found.append(
                {
                    "workload": f"{obj['kind']} {obj['metadata']['name']}",
                    "volume": volume["name"],
                    "mounts": list(dict.fromkeys(m["mountPath"] for m in mounts)),
                }
            )
    return found


def _job_pod(pod: dict) -> bool:
    return any(o.get("kind") == "Job" for o in (pod.get("metadata") or {}).get("ownerReferences") or [])


def _ready(pod: dict) -> bool:
    status = pod.get("status") or {}
    containers = status.get("containerStatuses") or []
    return status.get("phase") == "Running" and bool(containers) and all(c.get("ready") for c in containers)


def _failed(pod: dict) -> bool:
    status = pod.get("status") or {}
    waiting = [((c.get("state") or {}).get("waiting") or {}).get("reason") for c in status.get("containerStatuses") or []]
    return status.get("phase") == "Failed" or any(r in FAILED_REASONS for r in waiting)


def app_resources(
    app: App,
    pods: list[dict],
    usage: dict[tuple[str, str], tuple[float, int]],
    peaks: tuple[float | None, int | None],
    application_annotations: dict[str, str],
    rss: dict[tuple[str, str], int] | None = None,
) -> Resources:
    """The numbers of one app. An app that is off shows the requests saved at stop: what it frees.

    `rss`: the RSS memory by pod of a cluster with a Prometheus, the only used memory shown there; None
    without a Prometheus, the used memory is then the one of `usage` (metrics-server)."""
    cpu_req, cpu_lim, mem_req, mem_lim = sum_requests(pods)
    if app.state == AppState.OFF:
        cpu_req, mem_req = _saved_requests(application_annotations)
    keys = [((p.get("metadata") or {}).get("namespace", ""), p["metadata"]["name"]) for p in pods]
    used = [usage[k] for k in keys if k in usage]
    memory = [u[1] for u in used] if rss is None else [rss[k] for k in keys if k in rss]
    cronjobs = [w for w in app.workloads if w.kind == SUSPENDED_KIND]
    return Resources(
        cpu_request=cpu_req,
        cpu_limit=cpu_lim,
        mem_request=mem_req,
        mem_limit=mem_lim,
        cpu_used=sum(u[0] for u in used) if used else None,
        mem_used=sum(memory) if memory else None,
        cpu_peak_7d=peaks[0],
        mem_peak_7d=peaks[1],
        mem_used_before=_saved_used(application_annotations) if app.state == AppState.OFF else None,
        pods_ready=sum(1 for p in pods if _ready(p) and not _job_pod(p)),
        pods_expected=sum(w.replicas or 0 for w in app.workloads if w.kind in SCALED_KINDS),
        pods_failed=sum(1 for p in pods if _failed(p)),
        jobs_running=sum(1 for p in pods if _job_pod(p) and active(p)),
        cronjobs_active=sum(1 for w in cronjobs if not w.suspend),
        cronjobs_suspended=sum(1 for w in cronjobs if w.suspend),
    )


@dataclass
class NodeUsage:
    name: str
    cpu_alloc: float
    mem_alloc: int
    cpu_req: float = 0.0
    mem_req: int = 0
    # (app name, memory request on this node), biggest first; "other" for pods of no app
    blocks: list[tuple[str, int]] = field(default_factory=list)
    pool: str = ""
    mem_capacity: int = 0
    # Really used, None when not measured. The whole node (metrics-server): its apps, the system, the other pods
    cpu_used: float | None = None
    mem_used: int | None = None
    # (app name, memory used on this node), biggest first; None without a measure of the pods
    used_blocks: list[tuple[str, int]] | None = None
    schedulable: bool = True  # Kubernetes may place the pods of an app there

    @property
    def measured(self) -> bool:
        """The memory of the node and of its pods are known: the Nodes view shows what is really used."""
        return self.mem_used is not None and self.used_blocks is not None

    @property
    def mem_rest(self) -> int:
        """Used by the system, its cache and the pods of no app."""
        return max((self.mem_used or 0) - sum(m for _, m in self.used_blocks or []), 0)

    @property
    def mem_ratio(self) -> float:
        """Requests on allocatable."""
        return self.mem_req / self.mem_alloc if self.mem_alloc else 0.0

    @property
    def used_ratio(self) -> float:
        return (self.mem_used or 0) / self.mem_capacity if self.mem_capacity else 0.0

    @property
    def cpu_ratio(self) -> float:
        cpu = self.cpu_req if self.cpu_used is None else self.cpu_used
        return cpu / self.cpu_alloc if self.cpu_alloc else 0.0

    @property
    def cpu_loaded(self) -> bool:
        return self.cpu_ratio > LOADED_RATIO

    @property
    def mem_loaded(self) -> bool:
        return (self.mem_ratio if self.mem_used is None else self.used_ratio) > LOADED_RATIO

    @property
    def loaded(self) -> bool:
        return self.cpu_loaded or self.mem_loaded

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "pool": self.pool,
            "cpuAlloc": self.cpu_alloc,
            "memAlloc": self.mem_alloc,
            "memCapacity": self.mem_capacity,
            "cpuReq": self.cpu_req,
            "memReq": self.mem_req,
            "cpuUsed": self.cpu_used,
            "memUsed": self.mem_used,
            "loaded": self.loaded,
            "schedulable": self.schedulable,
            "blocks": [{"app": a, "mem": m} for a, m in self.blocks],
            "usedBlocks": None if self.used_blocks is None else [{"app": a, "mem": m} for a, m in self.used_blocks],
        }


def _schedulable(node: dict) -> bool:
    """Not cordoned, not kept for other pods by a taint (a node that is not ready has one too)."""
    spec = node.get("spec") or {}
    taints = spec.get("taints") or []
    return not spec.get("unschedulable") and not any(t.get("effect") in ("NoSchedule", "NoExecute") for t in taints)


def _biggest_first(by_app: dict[str, int]) -> list[tuple[str, int]]:
    return sorted(by_app.items(), key=lambda b: -b[1])


def node_usage(
    nodes: list[dict],
    pods: list[dict],
    app_of: Callable[[dict], str | None],
    pool_labels: list[str] | None = None,
    node_metrics: dict[str, tuple[float, int]] | None = None,
    pod_memory: dict[tuple[str, str], int] | None = None,
) -> list[NodeUsage]:
    """Each node's allocatable, requests and real use, split into apps. `node_metrics`: (CPU, memory) used by node;
    `pod_memory`: memory used by (namespace, pod), of the apps only: the rest of a node is what they do not explain."""
    usage = {}
    for node in nodes:
        meta, status = node.get("metadata") or {}, node.get("status") or {}
        allocatable = status.get("allocatable") or {}
        labels = meta.get("labels") or {}
        pool = next((labels[k] for k in pool_labels or [] if k in labels), "")
        name, mem_alloc = meta.get("name", ""), int(quantity(allocatable.get("memory")))
        capacity = int(quantity((status.get("capacity") or {}).get("memory"))) or mem_alloc
        cpu_used, mem_used = (node_metrics or {}).get(name, (None, None))
        usage[name] = NodeUsage(
            name,
            quantity(allocatable.get("cpu")),
            mem_alloc,
            pool=pool,
            mem_capacity=capacity,
            cpu_used=cpu_used,
            mem_used=mem_used,
            schedulable=_schedulable(node),
        )
    by_app: dict[str, dict[str, int]] = {name: {} for name in usage}
    used_by_app: dict[str, dict[str, int]] = {name: {} for name in usage}
    for pod in filter(active, pods):
        node = usage.get((pod.get("spec") or {}).get("nodeName"))
        if node is None:
            continue
        cpu, _, mem, _ = pod_resources(pod)
        node.cpu_req += cpu
        node.mem_req += mem
        app = app_of(pod)
        by_app[node.name][app or "other"] = by_app[node.name].get(app or "other", 0) + mem
        meta = pod["metadata"]
        used = (pod_memory or {}).get((meta.get("namespace", ""), meta["name"]))
        if app and used:
            used_by_app[node.name][app] = used_by_app[node.name].get(app, 0) + used
    for node in usage.values():
        node.blocks = _biggest_first(by_app[node.name])
        if pod_memory:
            node.used_blocks = _biggest_first(used_by_app[node.name])
            if node.mem_used is not None:  # two measures a few seconds apart: never less than its apps
                node.mem_used = max(node.mem_used, sum(used_by_app[node.name].values()))
    return list(usage.values())
