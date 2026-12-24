import asyncio
import copy
import json
from pathlib import Path

import pytest
from kubernetes import client

from kube_power import annotations as ann
from kube_power.classify import stop_plan
from kube_power.config import Settings
from kube_power.model import AppState
from kube_power.power import PowerExecutor
from kube_power.state import EventHub, StateCache

DATA = Path(__file__).parent / "data"


def _application(name="immich", annotations=None):
    app = json.loads((DATA / "application-immich.json").read_text())
    app["metadata"]["name"] = name
    app["metadata"]["annotations"] = dict(annotations or {})
    return app


def _deployment(name, ns="immich", replicas=1, annotations=None):
    return {
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ns, "annotations": dict(annotations or {}), "labels": {}},
        "spec": {"replicas": replicas, "selector": {"matchLabels": {"app": name}}},
        "status": {"readyReplicas": replicas},
    }


def _pod(name, app, ns="immich"):
    return {"metadata": {"name": name, "namespace": ns, "labels": {"app": app}}, "status": {"phase": "Running"}, "spec": {}}


class FakeSource:
    """A cluster seen by the state cache: lists, then a watch stream per kind."""

    def __init__(self, applications=(), workloads=(), pods=(), ops=None):
        self.objects = {"Application": list(applications), "Deployment": list(workloads), "StatefulSet": [], "CronJob": []}
        self.pods_list = list(pods)
        self.nodes_list = []
        self.events: dict[str, list] = {}
        self.fail = None
        self.fake_ops = ops
        self.lists = 0

    def list(self, kind):
        if self.fail:
            raise self.fail
        self.lists += 1
        return copy.deepcopy(self.objects[kind]), "1"

    def watch(self, kind, resource_version):
        yield from self.events.pop(kind, [])

    def pods(self):
        if self.fail:
            raise self.fail
        return copy.deepcopy(self.pods_list)

    def nodes(self):
        return self.nodes_list

    def metrics(self, namespaces):
        if self.fail:
            raise self.fail
        return {
            ("immich", p["metadata"]["name"]): (0.1, 1000) for p in self.pods_list if p["metadata"]["namespace"] in namespaces
        }

    def node_metrics(self):
        if self.fail:
            raise self.fail
        return {n["metadata"]["name"]: (1.5, 5000) for n in self.nodes_list}

    def prometheus(self):
        return getattr(self, "prom", None)

    def ops(self):
        return self.fake_ops


class Registry:
    def __init__(self, names):
        self.names = names

    def clusters(self):
        from kube_power.clusters import Cluster

        return [Cluster(n, f"https://{n}", "secret", None) for n in self.names]


def _cache(sources, settings=None):
    settings = settings or Settings()
    settings.protected = ["argocd", "kube-power"]
    hub = EventHub()
    cache = StateCache(Registry(list(sources)), settings, hub, source_factory=lambda cluster, registry: sources[cluster.name])
    cache.attach()
    return cache, hub


def test_resync_builds_apps():
    source = FakeSource([_application()], [_deployment("immich-server", replicas=2)], [_pod("s-1", "immich-server")])
    cache, _ = _cache({"k3s": source})
    cache.resync("k3s")
    (app,) = cache.apps()
    assert (app.cluster, app.name, app.state) == ("k3s", "immich", AppState.ON)
    assert [w.name for w in app.workloads] == ["immich-server"]
    assert cache.get("k3s", "immich") is app and cache.get("k3s", "nope") is None
    assert [p["metadata"]["name"] for p in cache.pods("k3s", "immich")] == ["s-1"]
    assert cache.reachable("k3s") == (True, "")
    assert cache.ready()


def test_apps_filtered_by_cluster():
    cache, _ = _cache({"k3s": FakeSource([_application("a")]), "lab": FakeSource([_application("b")])})
    cache.resync("k3s")
    cache.resync("lab")
    assert [a.name for a in cache.apps(["lab"])] == ["b"]
    assert sorted(a.name for a in cache.apps()) == ["a", "b"]


async def test_interrupted_on_startup(ops, clock):
    # kube-power died in the middle of a stop: the Application says stopping, no action runs here
    application = ops.add_application("immich", annotations={ann.STATE: "stopping", ann.BY: "alex"})
    application["status"]["resources"] = [{"group": "apps", "kind": "Deployment", "namespace": "immich", "name": "server"}]
    ops.add_workload("Deployment", "immich", "server", replicas=0, annotations={ann.REPLICAS: "2"})
    source = FakeSource([application], [ops.workloads[("Deployment", "immich", "server")]], ops=ops)
    cache, _ = _cache({"k3s": source})
    cache.resync("k3s")
    app = cache.get("k3s", "immich")
    assert app.state == AppState.INTERRUPTED and app.by == "alex"
    # while this process runs the action, it is stopping, not interrupted
    cache.running[("k3s", "immich")] = AppState.STOPPING
    cache.resync("k3s")
    assert cache.get("k3s", "immich").state == AppState.STOPPING
    cache.running.clear()
    # Retry: the stop plan of the interrupted app completes, saved replicas kept
    result = await PowerExecutor(ops, clock=clock, sleep=clock.sleep).run(app, stop_plan(app, None), "alex", 300)
    assert result == AppState.OFF
    assert ops.workloads[("Deployment", "immich", "server")]["metadata"]["annotations"][ann.REPLICAS] == "2"


def test_running_action_shows_its_state():
    # the action was just started here: its state shows before the first annotation comes back
    source = FakeSource([_application()], [_deployment("immich-server")])
    cache, hub = _cache({"k3s": source})
    cache.resync("k3s")
    queue = hub.subscribe(lambda c: True)
    cache.running[("k3s", "immich")] = AppState.STARTING
    cache.rebuild("k3s")
    assert cache.get("k3s", "immich").state == AppState.STARTING
    assert queue.get_nowait()["state"] == "starting"
    del cache.running[("k3s", "immich")]
    cache.rebuild("k3s")
    assert cache.get("k3s", "immich").state == AppState.ON


async def test_hub_filters_by_visibility():
    hub = EventHub()
    lab_only = hub.subscribe(lambda c: c == "lab")
    everything = hub.subscribe(lambda c: True)
    hub.publish({"type": "state", "cluster": "k3s", "app": "immich", "state": "off"})
    hub.publish({"type": "state", "cluster": "lab", "app": "web", "state": "on"})
    assert lab_only.get_nowait()["cluster"] == "lab"
    assert lab_only.empty()
    assert everything.qsize() == 2
    hub.unsubscribe(lab_only)
    hub.publish({"type": "state", "cluster": "lab", "app": "web", "state": "off"})
    assert lab_only.empty()
    hub.unsubscribe(lab_only)  # twice: no error


def test_hub_drops_events_for_slow_subscriber():
    hub = EventHub(queue_size=1)
    q = hub.subscribe(lambda c: True)
    hub.publish({"type": "state", "cluster": "a", "app": "x"})
    hub.publish({"type": "state", "cluster": "a", "app": "y"})  # full: dropped, the browser refetches anyway
    assert q.qsize() == 1


def test_state_event_published_on_change():
    source = FakeSource([_application()], [_deployment("immich-server")], [_pod("s-1", "immich-server")])
    cache, hub = _cache({"k3s": source})
    cache.resync("k3s")
    q = hub.subscribe(lambda c: True)
    changed = _application(annotations={ann.STATE: "off", ann.BY: "alex", ann.AT: "now"})
    cache.apply("k3s", "Application", "MODIFIED", changed)
    event = q.get_nowait()
    assert event == {"type": "state", "cluster": "k3s", "app": "immich", "state": "off", "by": "alex", "at": "now", "error": ""}
    # a pod count change only: no SSE event
    source.pods_list.append(_pod("s-2", "immich-server"))
    cache.refresh_pods("k3s")
    assert q.empty()
    assert len(cache.pods("k3s", "immich")) == 2
    # a workload change that does not change the state: none either
    cache.apply("k3s", "Deployment", "MODIFIED", _deployment("immich-server", replicas=0))
    assert q.empty()
    assert cache.get("k3s", "immich").workloads[0].replicas == 0


def test_apply_added_and_deleted():
    cache, hub = _cache({"k3s": FakeSource()})
    cache.resync("k3s")
    q = hub.subscribe(lambda c: True)
    cache.apply("k3s", "Application", "ADDED", _application("new"))
    assert cache.get("k3s", "new") is not None
    assert q.get_nowait()["state"] == "on"
    cache.apply("k3s", "Application", "DELETED", _application("new"))
    assert cache.get("k3s", "new") is None
    assert q.get_nowait() == {"type": "removed", "cluster": "k3s", "app": "new"}
    cache.apply("k3s", "Deployment", "ADDED", _deployment("x"))
    cache.apply("k3s", "Deployment", "DELETED", _deployment("x"))
    cache.apply("k3s", "Application", "BOOKMARK", {"metadata": {}})


def test_application_of_another_cluster_ignored():
    other = _application("elsewhere")
    other["spec"]["destination"] = {"server": "https://prod:6443"}
    cache, _ = _cache({"k3s": FakeSource([_application(), other])})
    cache.resync("k3s")
    assert [a.name for a in cache.apps()] == ["immich"]
    cache.apply("k3s", "Application", "ADDED", other)
    assert cache.get("k3s", "elsewhere") is None


def test_unreachable_cluster_does_not_block_others():
    bad = FakeSource()
    bad.fail = RuntimeError("connection refused")
    cache, _ = _cache({"k3s": FakeSource([_application()]), "lab": bad})
    cache.resync("k3s")
    with pytest.raises(RuntimeError):
        cache.resync("lab")
    cache.mark_down("lab", RuntimeError("connection refused"))
    assert cache.reachable("lab") == (False, "connection refused")
    assert [a.name for a in cache.apps()] == ["immich"]
    assert not cache.ready()
    assert cache.clusters() == ["k3s", "lab"]


async def test_watch_loop_backoff_and_events():
    source = FakeSource([_application()])
    source.events["Application"] = [("MODIFIED", _application(annotations={ann.STATE: "off"}))]
    cache, _ = _cache({"k3s": source})
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 1:
            source.fail = RuntimeError("down")
        elif len(sleeps) >= 4:
            raise asyncio.CancelledError

    cache.sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        await cache.watch_loop("k3s", "Application")
    await asyncio.sleep(0)  # the callbacks scheduled from the watch thread
    assert cache.get("k3s", "immich").state == AppState.OFF
    assert sleeps == [1, 1, 2, 4]  # stream ended, then failures with backoff
    assert cache.reachable("k3s")[0] is False


async def test_refresh_loop_reads_pods():
    source = FakeSource([_application()], [_deployment("immich-server")], [_pod("s-1", "immich-server")])
    cache, _ = _cache({"k3s": source})
    cache.resync("k3s")
    source.pods_list = []
    calls = []

    async def fake_sleep(seconds):
        calls.append(seconds)
        raise asyncio.CancelledError

    cache.sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        await cache.refresh_loop("k3s")
    assert cache.pods("k3s", "immich") == [] and calls == [30]


async def test_refresh_loop_survives_errors():
    source = FakeSource([_application()])
    cache, _ = _cache({"k3s": source})
    source.fail = RuntimeError("down")
    calls = []

    async def fake_sleep(seconds):
        calls.append(seconds)
        raise asyncio.CancelledError

    cache.sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        await cache.refresh_loop("k3s")
    assert cache.reachable("k3s") == (False, "down")


async def test_run_starts_loops(monkeypatch):
    cache, _ = _cache({"k3s": FakeSource([_application()])})
    started = []

    async def loop(*args):
        started.append(args)

    monkeypatch.setattr(cache, "watch_loop", loop)
    for name in ("refresh_loop", "metrics_loop", "rss_loop", "prometheus_loop"):
        monkeypatch.setattr(cache, name, loop)
    await cache.run()
    assert ("k3s", "Application") in started and ("k3s",) in started
    assert len(started) == 8


def test_kubernetes_source(monkeypatch):
    from unittest import mock

    from kube_power.clusters import Cluster
    from kube_power.config import ArgocdSettings
    from kube_power.state import KubernetesSource

    def answer(items, version="", status=200):
        data = json.dumps({"items": items, "metadata": {"resourceVersion": version}}).encode()
        return mock.Mock(status=status, data=data)

    def named(name):  # as Kubernetes sends it, with what nobody reads
        return {"metadata": {"name": name, "managedFields": [{"manager": "kubectl"}]}}

    api = mock.Mock()
    cluster = Cluster("k3s", "https://k3s", "in-cluster", api, argocd=ArgocdSettings(namespace="gitops"))
    registry = mock.Mock()
    registry.argocd_client.return_value = (api, "gitops")
    with (
        mock.patch("kube_power.state.client.CustomObjectsApi") as custom,
        mock.patch("kube_power.state.client.AppsV1Api") as apps,
        mock.patch("kube_power.state.client.BatchV1Api"),
        mock.patch("kube_power.state.client.CoreV1Api") as core,
        mock.patch("kube_power.state.watch.Watch") as watcher,
    ):
        source = KubernetesSource(cluster, registry)
        custom.return_value.list_namespaced_custom_object.return_value = answer([named("immich")], "42")
        assert source.list("Application") == ([{"metadata": {"name": "immich"}, "kind": "Application"}], "42")
        custom.return_value.list_namespaced_custom_object.assert_called_with(
            "argoproj.io", "v1alpha1", "gitops", "applications", _preload_content=False
        )
        apps.return_value.list_deployment_for_all_namespaces.return_value = answer([named("web")], "7")
        assert source.list("Deployment") == ([{"metadata": {"name": "web"}, "kind": "Deployment"}], "7")
        watcher.return_value.stream.return_value = iter([{"type": "MODIFIED", "object": named("web")}])
        assert list(source.watch("Deployment", "7")) == [("MODIFIED", {"metadata": {"name": "web"}, "kind": "Deployment"})]
        _, kwargs = watcher.return_value.stream.call_args
        assert kwargs["resource_version"] == "7"
        core.return_value.list_pod_for_all_namespaces.return_value = answer([named("p")])
        core.return_value.list_node.return_value = answer([named("n")])
        assert source.pods() == [{"metadata": {"name": "p"}}] and source.nodes() == [{"metadata": {"name": "n"}}]
        core.return_value.list_node.return_value = answer([], status=403)
        with pytest.raises(client.ApiException) as error:
            source.nodes()
        assert error.value.status == 403
        assert source.ops().app_namespace == "gitops"
        assert source.prometheus() is None
        cluster.prometheus.url = "http://prom"
        assert source.prometheus().cluster == "k3s"
        custom.return_value.list_namespaced_custom_object.return_value = {"items": []}
        assert source.metrics(["immich"]) == {}
        custom.return_value.list_cluster_custom_object.return_value = {
            "items": [{"metadata": {"name": "n1"}, "usage": {"cpu": "1500m", "memory": "2Gi"}}]
        }
        assert source.node_metrics() == {"n1": (1.5, 2 * 2**30)}


def test_attach_reports_bad_argocd_cluster():
    from kube_power.clusters import Cluster

    class R:
        def clusters(self):
            return [Cluster("lab", "https://lab", "secret", None)]

    def factory(cluster, registry):
        raise LookupError("argocd.cluster 'hub' is not a registered cluster")

    cache = StateCache(R(), Settings(), EventHub(), source_factory=factory)
    cache.attach()
    assert cache.reachable("lab") == (False, "argocd.cluster 'hub' is not a registered cluster")


async def test_metrics_and_resources():
    source = FakeSource([_application()], [_deployment("immich-server", replicas=2)], [_pod("s-1", "immich-server")])
    source.pods_list[0]["spec"] = {
        "nodeName": "n1",
        "containers": [{"resources": {"requests": {"cpu": "500m", "memory": "1Gi"}}}],
    }
    source.nodes_list = [{"metadata": {"name": "n1", "labels": {}}, "status": {"allocatable": {"cpu": "4", "memory": "8Gi"}}}]
    cache, _ = _cache({"k3s": source})
    cache.resync("k3s")
    cache.stores["k3s"].nodes = source.nodes()
    calls = []

    async def fake_sleep(seconds):
        calls.append(seconds)
        raise asyncio.CancelledError

    cache.sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        await cache.metrics_loop("k3s")
    res = cache.resources("k3s", "immich")
    assert res.cpu_request == 0.5 and res.cpu_used == 0.1 and res.pods_expected == 2 and calls == [15]
    (node,) = cache.node_usage("k3s")
    assert node.blocks == [("immich", 2**30)]
    assert node.used_blocks == [("immich", 1000)] and (node.cpu_used, node.mem_used, node.mem_rest) == (1.5, 5000, 4000)
    source.fail = RuntimeError("no metrics")
    with pytest.raises(asyncio.CancelledError):
        await cache.metrics_loop("k3s")
    assert cache.stores["k3s"].usage == {} and cache.stores["k3s"].node_metrics == {}
    assert not cache.node_usage("k3s")[0].measured


async def test_rss_loop():
    source = FakeSource([_application()], [_deployment("immich-server")], [_pod("s-1", "immich-server")])
    cache, _ = _cache({"k3s": source})
    cache.resync("k3s")
    cache.stores["k3s"].usage = source.metrics(["immich"])
    await cache.rss_loop("k3s")  # no Prometheus: returns at once, the memory is metrics-server's
    assert cache.resources("k3s", "immich").mem_used == 1000

    class Prom:
        async def rss(self, namespaces):
            assert namespaces == ["immich"]
            assert cache.resources("k3s", "immich").mem_used is None  # not another metric before the first answer
            return {("immich", "s-1"): 700}

    source.prom = Prom()

    async def fake_sleep(seconds):
        assert seconds == 15
        raise asyncio.CancelledError

    cache.sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        await cache.rss_loop("k3s")
    res = cache.resources("k3s", "immich")
    assert res.mem_used == 700 and res.cpu_used == 0.1


async def test_prometheus_loop():
    source = FakeSource([_application()], [_deployment("immich-server")])
    cache, _ = _cache({"k3s": source})
    cache.resync("k3s")
    await cache.prometheus_loop("k3s")  # no Prometheus: returns at once

    class Prom:
        async def peaks(self, namespaces, pods):
            assert namespaces == ["immich"] and pods == ["immich-server-.*"]
            return 1.5, 2000

    source.prom = Prom()

    async def fake_sleep(seconds):
        assert seconds == 300
        raise asyncio.CancelledError

    cache.sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        await cache.prometheus_loop("k3s")
    assert cache.resources("k3s", "immich").cpu_peak_7d == 1.5
