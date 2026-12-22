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
LOADED_RATIO = 0.8  # a node whose requests pass 80 % of its allocatable CPU or memory is "loaded"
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


def _active(pod: dict) -> bool:
    return (pod.get("status") or {}).get("phase") in ACTIVE_PHASES


def _pod_resources(pod: dict) -> tuple[float, float, int, int]:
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
    for pod in filter(_active, pods):
        for i, value in enumerate(_pod_resources(pod)):
            totals[i] += value
    return totals[0], totals[1], int(totals[2]), int(totals[3])


def requests_annotation(cpu: float, mem: int) -> str:
    return json.dumps({"cpu": round(cpu, 3), "mem": int(mem)})


def _saved_requests(annotations: dict[str, str]) -> tuple[float, int]:
    try:
        data = json.loads(annotations.get(ann.REQUESTS, ""))
        return float(data["cpu"]), int(data["mem"])
    except (ValueError, KeyError, TypeError):
        return 0.0, 0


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
                    self.cluster, self.settings.url, exc,
                )  # fmt: skip
                self._error_logged = True
            return None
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
    pods_ready: int = 0
    pods_expected: int = 0
    pods_failed: int = 0
    jobs_running: int = 0
    cronjobs_active: int = 0
    cronjobs_suspended: int = 0

    def as_dict(self) -> dict:
        """camelCase keys, as the API returns them."""
        return {re.sub(r"_(\w)", lambda m: m[1].upper(), k): v for k, v in asdict(self).items()}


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
        pods_ready=sum(1 for p in pods if _ready(p) and not _job_pod(p)),
        pods_expected=sum(w.replicas or 0 for w in app.workloads if w.kind in SCALED_KINDS),
        pods_failed=sum(1 for p in pods if _failed(p)),
        jobs_running=sum(1 for p in pods if _job_pod(p) and _active(p)),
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

    @property
    def mem_ratio(self) -> float:
        return self.mem_req / self.mem_alloc if self.mem_alloc else 0.0

    @property
    def cpu_ratio(self) -> float:
        return self.cpu_req / self.cpu_alloc if self.cpu_alloc else 0.0

    @property
    def loaded(self) -> bool:
        return max(self.mem_ratio, self.cpu_ratio) > LOADED_RATIO

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "pool": self.pool,
            "cpuAlloc": self.cpu_alloc,
            "memAlloc": self.mem_alloc,
            "cpuReq": self.cpu_req,
            "memReq": self.mem_req,
            "loaded": self.loaded,
            "blocks": [{"app": a, "mem": m} for a, m in self.blocks],
        }


def node_usage(
    nodes: list[dict], pods: list[dict], app_of: Callable[[dict], str | None], pool_labels: list[str] | None = None
) -> list[NodeUsage]:
    """Each node's allocatable and requests, split into apps by memory request."""
    usage = {}
    for node in nodes:
        meta, status = node.get("metadata") or {}, node.get("status") or {}
        allocatable = status.get("allocatable") or {}
        labels = meta.get("labels") or {}
        pool = next((labels[k] for k in pool_labels or [] if k in labels), "")
        usage[meta.get("name")] = NodeUsage(
            meta.get("name", ""), quantity(allocatable.get("cpu")), int(quantity(allocatable.get("memory"))), pool=pool
        )
    by_app: dict[str, dict[str, int]] = {name: {} for name in usage}
    for pod in filter(_active, pods):
        node = usage.get((pod.get("spec") or {}).get("nodeName"))
        if node is None:
            continue
        cpu, _, mem, _ = _pod_resources(pod)
        node.cpu_req += cpu
        node.mem_req += mem
        app = app_of(pod) or "other"
        by_app[node.name][app] = by_app[node.name].get(app, 0) + mem
    for node in usage.values():
        node.blocks = sorted(by_app[node.name].items(), key=lambda b: -b[1])
    return list(usage.values())
