import json
from unittest import mock

import httpx
import pytest

from kube_power import annotations as ann
from kube_power.config import PrometheusSettings
from kube_power.model import App, AppKind, AppState, Workload
from kube_power.resources import (
    PrometheusClient,
    app_resources,
    empty_dirs,
    metrics_usage,
    node_usage,
    pod_patterns,
    quantity,
    requests_annotation,
    sum_requests,
)


def test_quantity_parsing():
    assert quantity("100m") == pytest.approx(0.1)
    assert quantity("1.5") == 1.5
    assert quantity("256Mi") == 268435456
    assert quantity("1G") == 10**9
    assert quantity("2Ki") == 2048
    assert quantity("1e3") == 1000
    assert quantity("500n") == pytest.approx(5e-7)
    assert quantity("") == 0 and quantity(None) == 0
    assert quantity(3) == 3


def _pod(name, cpu_req=None, mem_req=None, cpu_lim=None, mem_lim=None, phase="Running", node="n1", ns="immich", containers=1):
    resources = {"requests": {}, "limits": {}}
    if cpu_req:
        resources["requests"]["cpu"] = cpu_req
    if mem_req:
        resources["requests"]["memory"] = mem_req
    if cpu_lim:
        resources["limits"]["cpu"] = cpu_lim
    if mem_lim:
        resources["limits"]["memory"] = mem_lim
    return {
        "metadata": {"name": name, "namespace": ns, "labels": {}},
        "spec": {"nodeName": node, "containers": [{"name": f"c{i}", "resources": resources} for i in range(containers)]},
        "status": {"phase": phase, "containerStatuses": [{"ready": phase == "Running"}]},
    }


def test_sum_requests_ignores_completed_pods():
    pods = [
        _pod("a", "100m", "128Mi", "500m", "256Mi", containers=2),
        _pod("b", "1", "1Gi"),
        _pod("done", "4", "8Gi", phase="Succeeded"),
        _pod("failed", "4", "8Gi", phase="Failed"),
        _pod("none"),
    ]
    cpu_req, cpu_lim, mem_req, mem_lim = sum_requests(pods)
    assert cpu_req == pytest.approx(1.2) and cpu_lim == pytest.approx(1.0)
    assert mem_req == 2 * 128 * 2**20 + 2**30 and mem_lim == 2 * 256 * 2**20


def test_init_containers_counted_when_bigger():
    pod = _pod("a", "100m", "128Mi")
    pod["spec"]["initContainers"] = [{"resources": {"requests": {"cpu": "2", "memory": "64Mi"}}}]
    cpu_req, _, mem_req, _ = sum_requests([pod])
    assert cpu_req == 2 and mem_req == 128 * 2**20


async def test_metrics_usage():
    api = mock.Mock()
    with mock.patch("kube_power.resources.client.CustomObjectsApi") as custom:
        custom.return_value.list_namespaced_custom_object.return_value = {
            "items": [
                {
                    "metadata": {"name": "a"},
                    "containers": [{"usage": {"cpu": "250m", "memory": "100Mi"}}, {"usage": {"cpu": "50m", "memory": "28Mi"}}],
                }
            ]
        }
        usage = await metrics_usage(api, ["immich"])
        custom.return_value.list_namespaced_custom_object.assert_called_with("metrics.k8s.io", "v1beta1", "immich", "pods")
        assert usage == {("immich", "a"): (pytest.approx(0.3), 128 * 2**20)}
        custom.return_value.list_namespaced_custom_object.side_effect = RuntimeError("no metrics-server")
        assert await metrics_usage(api, ["immich"]) == {}


def _client(handler, **settings):
    return PrometheusClient(
        PrometheusSettings(url="http://prom:9090", **settings), cluster="k3s", transport=httpx.MockTransport(handler)
    )


def test_pod_patterns():
    workloads = [
        Workload("Deployment", "immich", "server", 1, None, {}),
        Workload("CronJob", "immich", "backup", None, False, {}),
    ]
    assert pod_patterns(workloads) == ["server-.*", "backup-.*"]


async def test_prometheus_query_text():
    queries = []

    def handler(request):
        queries.append(request.url.params["query"])
        assert request.headers.get("x-scope-orgid") == "home"
        assert request.headers.get("authorization") == "Bearer t"
        value = "0.5" if "cpu" in request.url.params["query"] else "1048576"
        return httpx.Response(200, json={"status": "success", "data": {"result": [{"value": [0, value]}]}})

    with mock.patch.dict("os.environ", {"PROM_AUTH": "Bearer t"}):
        prom = _client(handler, headers={"X-Scope-OrgID": "home"}, auth_header_env="PROM_AUTH")
        assert await prom.peaks(["immich"], ["server-.*", "pg-.*"]) == (0.5, 1048576)
    selector = 'namespace=~"immich",pod=~"server-.*|pg-.*",container!=""'
    assert queries == [
        f"max_over_time(sum(rate(container_cpu_usage_seconds_total{{{selector}}}[5m]))[7d:5m])",
        f"max_over_time(sum(container_memory_rss{{{selector}}})[7d:5m])",
    ]


async def test_prometheus_cluster_label(tmp_path):
    queries = []
    (tmp_path / "auth").write_text("Basic abc\n")

    def handler(request):
        queries.append(request.url.params["query"])
        assert request.headers["authorization"] == "Basic abc"
        return httpx.Response(200, json={"status": "success", "data": {"result": []}})

    prom = _client(handler, cluster_label="cluster", auth_header_file=str(tmp_path / "auth"))
    assert await prom.peaks(["a"], ["x-.*"]) == (None, None)  # no data: unknown, not 0
    assert 'cluster="k3s"' in queries[0]


async def test_prometheus_error_gives_none(caplog):
    prom = _client(lambda request: httpx.Response(500, text="boom"))
    assert await prom.peaks(["immich"], ["s-.*"]) == (None, None)
    assert await prom.peaks(["immich"], ["s-.*"]) == (None, None)
    assert len([r for r in caplog.records if "Prometheus" in r.getMessage()]) == 1  # logged once per cluster
    assert await prom.peaks([], []) == (None, None)


async def test_prometheus_rss_by_pod():
    queries = []

    def handler(request):
        queries.append(request.url.params["query"])
        result = [
            {"metric": {"namespace": "immich", "pod": "server-1"}, "value": [0, "1048576"]},
            {"metric": {"namespace": "immich", "pod": "pg-0"}, "value": [0, "2048"]},
        ]
        return httpx.Response(200, json={"status": "success", "data": {"result": result}})

    prom = _client(handler, cluster_label="cluster")
    assert await prom.rss(["awx", "immich"]) == {("immich", "server-1"): 1048576, ("immich", "pg-0"): 2048}
    assert queries == ['sum by (namespace, pod) (container_memory_rss{namespace=~"awx|immich",container!="",cluster="k3s"})']
    assert await prom.rss([]) == {} and len(queries) == 1


async def test_prometheus_rss_error_gives_nothing(caplog):
    prom = _client(lambda request: httpx.Response(500, text="boom"))
    assert await prom.rss(["immich"]) == {} and await prom.rss(["immich"]) == {}
    assert len([r for r in caplog.records if "Prometheus" in r.getMessage()]) == 1  # logged once per cluster


def _node(name, cpu="4", mem="8Gi"):
    return {"metadata": {"name": name, "labels": {}}, "status": {"allocatable": {"cpu": cpu, "memory": mem}}}


def test_node_usage_blocks():
    pods = [
        _pod("a1", "500m", "1Gi", node="n1"),
        _pod("a2", "500m", "1Gi", node="n1"),
        _pod("b1", "1", "2Gi", node="n1"),
        _pod("c1", "1", "512Mi", node="n2"),
        _pod("x", "1", "1Gi", node="n2"),  # not in any app
        _pod("done", "1", "1Gi", node="n1", phase="Succeeded"),
    ]
    apps = {"a1": "immich", "a2": "immich", "b1": "nextcloud", "c1": "immich"}
    usage = node_usage([_node("n1"), _node("n2", "2", "4Gi")], pods, lambda p: apps.get(p["metadata"]["name"]))
    n1, n2 = usage
    assert (n1.name, n1.cpu_alloc, n1.mem_alloc) == ("n1", 4, 8 * 2**30)
    assert n1.cpu_req == 2 and n1.mem_req == 4 * 2**30
    assert n1.blocks == [("nextcloud", 2 * 2**30), ("immich", 2 * 2**30)] or n1.blocks == [
        ("immich", 2 * 2**30),
        ("nextcloud", 2 * 2**30),
    ]
    assert n2.blocks == [("other", 2**30), ("immich", 512 * 2**20)]
    assert n2.mem_ratio == pytest.approx(1.5 / 4)
    assert n1.loaded is False
    assert node_usage([_node("n3", "1", "1Gi")], [_pod("big", "1", "900Mi", node="n3")], lambda p: "a")[0].loaded


def test_node_usage_is_what_is_really_used():
    node = _node("n1", "4", "7Gi")
    node["status"]["capacity"] = {"memory": "8Gi"}
    pods = [
        _pod("a1", "1", "3Gi", node="n1"),
        _pod("a2", "1", "3Gi", node="n1"),
        _pod("b1", node="n1"),
        _pod("job", node="n1"),  # in the namespace of an app, but of no app
        _pod("new", node="n1"),  # not measured yet
    ]
    apps = {"a1": "immich", "a2": "immich", "b1": "nextcloud", "new": "nextcloud"}
    memory = {("immich", "a1"): 100, ("immich", "a2"): 200, ("immich", "b1"): 700, ("immich", "job"): 50}

    def usage(node_metrics, memory):
        return node_usage([node], pods, lambda p: apps.get(p["metadata"]["name"]), None, node_metrics, memory)[0]

    n1 = usage({"n1": (0.5, 5000)}, memory)
    assert n1.used_blocks == [("nextcloud", 700), ("immich", 300)] and n1.mem_rest == 4000 and n1.measured
    assert n1.mem_capacity == 8 * 2**30 and n1.used_ratio == pytest.approx(5000 / 2**33)
    assert n1.mem_ratio > 0.8 and not n1.loaded  # much reserved, little used
    assert usage({"n1": (0.5, 7 * 2**30)}, memory).loaded and usage({"n1": (3.5, 5000)}, memory).loaded
    assert usage({"n1": (3.5, 5000)}, memory).cpu_loaded and not usage({"n1": (3.5, 5000)}, memory).mem_loaded
    assert usage({"n1": (0.5, 900)}, memory).mem_used == 1000  # never less than its apps
    for missing in (usage({}, memory), usage({"n1": (0.5, 5000)}, {})):
        assert not missing.measured
    assert usage({}, memory).loaded  # not measured: its requests
    assert n1.as_dict()["usedBlocks"][0] == {"app": "nextcloud", "mem": 700} and usage({}, {}).as_dict()["usedBlocks"] is None


def test_a_node_that_takes_no_new_pod():
    def schedulable(spec):
        return node_usage([_node("n1", "4", "8Gi") | {"spec": spec}], [], lambda p: None)[0].as_dict()["schedulable"]

    assert schedulable({}) and schedulable({"taints": [{"key": "a", "effect": "PreferNoSchedule"}]})
    assert not schedulable({"unschedulable": True})
    assert not schedulable({"taints": [{"key": "node.kubernetes.io/not-ready", "effect": "NoExecute"}]})
    assert not schedulable({"taints": [{"key": "node-role.kubernetes.io/control-plane", "effect": "NoSchedule"}]})


def test_memory_used_before_the_stop():
    saved = {ann.REQUESTS: requests_annotation(1, 4096, 1500)}
    off = app_resources(_app(AppState.OFF), [], {}, (None, None), saved)
    assert (off.mem_request, off.mem_used, off.mem_used_before) == (4096, None, 1500)
    assert app_resources(_app(), [], {}, (None, None), saved).mem_used_before is None  # on
    old = {ann.REQUESTS: requests_annotation(1, 4096)}  # stopped by an older version, or not measured
    assert app_resources(_app(AppState.OFF), [], {}, (None, None), old).mem_used_before is None


def _app(state=AppState.ON, annotations=None):
    return App(
        "k3s",
        "immich",
        "argocd",
        AppKind.SIMPLE,
        state,
        "",
        [
            Workload("Deployment", "immich", "server", 2, None, {}, ready=2),
            Workload("StatefulSet", "immich", "pg", 1, None, {}, ready=0),
            Workload("CronJob", "immich", "backup", None, True, {}),
            Workload("CronJob", "immich", "sync", None, False, {}),
        ],
    )


def test_app_resources_counts_and_usage():
    pods = [_pod("server-1", "500m", "1Gi"), _pod("server-2", "500m", "1Gi"), _pod("pg-0", "1", "2Gi", phase="Pending")]
    pods.append(_pod("backup-1", "100m", "64Mi"))
    pods[-1]["metadata"]["ownerReferences"] = [{"kind": "Job", "name": "backup-1"}]
    pods.append(_pod("crash", "100m", "64Mi"))
    pods[-1]["status"]["containerStatuses"] = [{"ready": False, "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]
    usage = {("immich", "server-1"): (0.2, 100), ("immich", "server-2"): (0.1, 50)}
    res = app_resources(_app(), pods, usage, (1.5, 4000), {})
    assert res.cpu_request == pytest.approx(2.2) and res.mem_request == 4 * 2**30 + 128 * 2**20
    assert res.cpu_used == pytest.approx(0.3) and res.mem_used == 150
    assert (res.cpu_peak_7d, res.mem_peak_7d) == (1.5, 4000)
    assert (res.pods_ready, res.pods_expected, res.pods_failed) == (2, 3, 1)  # job pods are not counted as ready pods
    assert (res.jobs_running, res.cronjobs_active, res.cronjobs_suspended) == (1, 1, 1)


def test_app_resources_memory_used_is_the_rss_of_prometheus():
    pods = [_pod("server-1"), _pod("server-2")]
    usage = {("immich", "server-1"): (0.2, 100), ("immich", "server-2"): (0.1, 50)}
    rss = {("immich", "server-1"): 70, ("immich", "server-2"): 20, ("other", "server-1"): 5}
    res = app_resources(_app(), pods, usage, (None, None), {}, rss)
    assert res.mem_used == 90 and res.cpu_used == pytest.approx(0.3)  # the CPU stays metrics-server's
    assert app_resources(_app(), pods, {}, (None, None), {}, rss).mem_used == 90  # without metrics-server
    assert app_resources(_app(), pods, usage, (None, None), {}, {}).mem_used is None  # never another metric instead


def test_app_resources_without_metrics():
    res = app_resources(_app(), [_pod("server-1", "1", "1Gi")], {}, (None, None), {})
    assert res.cpu_used is None and res.mem_used is None and res.cpu_peak_7d is None


def test_off_app_shows_saved_requests():
    saved = {ann.REQUESTS: requests_annotation(1.5, 3 * 2**30)}
    assert json.loads(saved[ann.REQUESTS]) == {"cpu": 1.5, "mem": 3 * 2**30}
    res = app_resources(_app(AppState.OFF), [], {}, (None, None), saved)
    assert res.cpu_request == 1.5 and res.mem_request == 3 * 2**30 and res.pods_ready == 0
    res = app_resources(_app(AppState.OFF), [], {}, (None, None), {ann.REQUESTS: "garbage"})
    assert res.cpu_request == 0


def test_resources_as_dict():
    res = app_resources(_app(), [], {}, (None, None), {})
    data = res.as_dict()
    assert data["cpuRequest"] == 0 and "memPeak7d" in data and data["podsExpected"] == 3


def test_empty_dirs():
    def template(*volumes, mounts=()):
        container = {"name": "main", "volumeMounts": [{"name": n, "mountPath": p} for n, p in mounts]}
        return {"spec": {"containers": [container], "initContainers": [container], "volumes": list(volumes)}}

    data, claim = {"name": "data", "emptyDir": {}}, {"name": "db", "persistentVolumeClaim": {"claimName": "db"}}
    deployment = {"kind": "Deployment", "metadata": {"name": "web"}}
    deployment["spec"] = {"template": template(data, claim, mounts=[("data", "/data"), ("data", "/cache"), ("db", "/db")])}
    job = {"kind": "CronJob", "metadata": {"name": "backup"}}
    job["spec"] = {"jobTemplate": {"spec": {"template": template({"name": "tmp", "emptyDir": {"medium": "Memory"}})}}}
    bare = {"kind": "StatefulSet", "metadata": {"name": "db"}}
    assert empty_dirs([deployment, job, bare]) == [
        {"workload": "Deployment web", "volume": "data", "mounts": ["/data", "/cache"]},
        {"workload": "CronJob backup", "volume": "tmp", "mounts": []},
    ]
