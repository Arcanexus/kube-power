import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from kube_power import annotations as ann
from kube_power.clusters import Cluster, ClusterStatus
from kube_power.config import ArgocdSettings, AuthSettings, LocalUser, OperatorRecipe, RoleSettings, Settings
from kube_power.history import Entry
from kube_power.model import AppState
from kube_power.resources import requests_annotation
from kube_power.state import EventHub, StateCache
from kube_power.web import api
from kube_power.web.app import create_app
from test_state import FakeSource, _application, _deployment, _pod


def _app(name, ns, kind="Deployment", workload=None, annotations=None):
    application = _application(name, annotations)
    application["spec"]["destination"]["namespace"] = ns
    application["status"]["resources"] = [{"group": "apps", "kind": kind, "namespace": ns, "name": workload or name}]
    application["status"]["summary"] = {}
    return application


class Registry:
    def __init__(self, clusters):
        self.by_name = {c.name: c for c in clusters}

    def clusters(self):
        return list(self.by_name.values())

    def statuses(self):
        return [ClusterStatus(c.name, c.server, c.source, True, "v1.35.2+k3s1") for c in self.by_name.values()]

    def get(self, name):
        return self.by_name.get(name)


class HoldExecutor:
    """Runs nothing: each run waits until the test opens the gate."""

    runs: list = []
    gate: asyncio.Event | None = None

    def __init__(self, ops):
        self.ops = ops

    async def run(self, app, steps, user, timeout, freed=None):
        HoldExecutor.runs.append((app.cluster, app.name, [s.action for s in steps], user, timeout, freed))
        HoldExecutor.gate = HoldExecutor.gate or asyncio.Event()
        await HoldExecutor.gate.wait()
        return AppState.OFF


class FakeHistory:
    def __init__(self):
        self.entries = [
            Entry("2026-12-21T10:00:00Z", "k3s", "immich", "stop", "alex", "off", 12.0),
            Entry("2026-12-21T11:00:00Z", "lab", "web", "start", "bob", "on", 30.0),
        ]

    def list(self, cluster=None, app=None, user=None):
        return [
            e
            for e in self.entries
            if (cluster is None or e.cluster == cluster) and (app is None or e.app == app) and (user is None or e.user == user)
        ]


@pytest.fixture(autouse=True)
def _reset_executor():
    HoldExecutor.runs, HoldExecutor.gate = [], None


def _settings(secret_dir=None, **auth):
    settings = Settings()
    settings.protected = ["argocd", "kube-power"]
    settings.operators = {
        "n8n": OperatorRecipe(
            namespaces=["n8n"], operator_kind="Deployment", operator_selector="", block_if_pods="app=n8n-worker"
        )
    }
    if secret_dir is not None:
        settings.auth = AuthSettings(enabled=True, secret_dir=str(secret_dir), **auth)
    return settings


class PodOps:
    """KubeOps that only lists pods: the live pods of a namespace, read when a stop is asked."""

    def __init__(self, pods=(), fail=False):
        self.pods, self.fail, self.calls = list(pods), fail, []

    def list_pods(self, ns, selector=""):
        self.calls.append((ns, selector))
        if self.fail:
            raise RuntimeError("cluster unreachable")
        return [p for p in self.pods if p["metadata"]["namespace"] == ns]


def _sources(job_running=False, live_ops=None):
    k3s_pods = [_pod("server-1", "immich")]
    if job_running:
        k3s_pods.append(_pod("worker-1", "n8n-worker", ns="n8n"))
    k3s = FakeSource(
        [_app("immich", "immich"), _app("argocd", "argocd", workload="argocd-server"), _app("n8n", "n8n")],
        [_deployment("immich", replicas=1), _deployment("argocd-server", ns="argocd"), _deployment("n8n", ns="n8n")],
        k3s_pods,
        ops=live_ops or PodOps(k3s_pods),
    )
    lab = FakeSource([_app("web", "web")], [_deployment("web", ns="web")], ops=object())
    return {"k3s": k3s, "lab": lab}


def _client(settings, sources=None, history=None):
    sources = sources or _sources()
    clusters = [
        Cluster("k3s", "https://k3s", "secret", None, argocd=ArgocdSettings(url="https://argocd.example.com/")),
        Cluster("lab", "https://lab", "secret", None),
    ]
    hub = EventHub()
    cache = StateCache(Registry(clusters), settings, hub, source_factory=lambda cluster, registry: sources[cluster.name])
    cache.attach()
    for name in sources:
        cache.resync(name)
    node = {"metadata": {"name": "node-1", "labels": {}}, "status": {"allocatable": {"cpu": "4", "memory": "8Gi"}}}
    cache.stores["k3s"].nodes = [node]  # read by the refresh loop
    app = create_app(settings, cache, history=history, executor=HoldExecutor, background=False)
    return TestClient(app, headers={"Accept-Language": "fr"}), cache


def _bob(secret_dir, monkeypatch, permissions=("power",)):
    monkeypatch.setenv("BOB_PASSWORD", "bobpw")
    roles = {"lab-ops": RoleSettings(list(permissions), ["lab"])}
    return _settings(secret_dir, roles=roles, users=[LocalUser("bob", "lab-ops", password_env="BOB_PASSWORD")])


BOB = ("bob", "bobpw")
STOP = "/api/clusters/k3s/apps/immich/stop"


def test_list_apps_filtered_by_role(secret_dir, monkeypatch):
    c, _ = _client(_bob(secret_dir, monkeypatch))
    with c:
        assert [(a["cluster"], a["name"]) for a in c.get("/api/apps", auth=BOB).json()] == [("lab", "web")]
        assert c.get("/api/apps?cluster=k3s", auth=BOB).json() == []
        assert [x["name"] for x in c.get("/api/clusters", auth=BOB).json()] == ["lab"]
        assert c.get("/api/clusters/k3s/nodes", auth=BOB).status_code == 403
        assert c.get("/api/clusters/k3s/apps/immich/plan", auth=BOB).status_code == 403
        admin = c.get("/api/apps", auth=("admin", "s3cret")).json()
        assert [(a["cluster"], a["name"]) for a in admin] == [
            ("k3s", "argocd"),
            ("k3s", "immich"),
            ("k3s", "n8n"),
            ("lab", "web"),
        ]


def test_stop_forbidden_on_invisible_cluster(secret_dir, monkeypatch):
    c, _ = _client(_bob(secret_dir, monkeypatch))
    with c:
        r = c.post(STOP, auth=BOB)
        assert r.status_code == 403
        assert HoldExecutor.runs == []
        assert c.post("/api/clusters/lab/apps/web/stop", auth=BOB).status_code == 202
    # without the power permission: refused before the API (login)
    c, _ = _client(_bob(secret_dir, monkeypatch, permissions=()))
    with c:
        assert c.post("/api/clusters/lab/apps/web/stop", auth=BOB).status_code == 403


def test_stop_unknown_404():
    c, _ = _client(_settings())
    with c:
        assert c.post("/api/clusters/k3s/apps/nope/stop").status_code == 404
        assert c.post("/api/clusters/nope/apps/immich/stop").status_code == 404
        assert c.get("/api/clusters/k3s/apps/nope/plan").status_code == 404
        assert c.get("/api/clusters/nope/nodes").status_code == 404


def test_stop_protected_409():
    c, _ = _client(_settings())
    with c:
        r = c.post("/api/clusters/k3s/apps/argocd/stop")
        assert r.status_code == 409 and "argocd" in r.json()["error"]
        assert c.post("/api/clusters/k3s/apps/argocd/start").status_code == 409
        assert HoldExecutor.runs == []


def test_stop_blocked_409():
    c, _ = _client(_settings(), _sources(job_running=True))
    with c:
        r = c.post("/api/clusters/k3s/apps/n8n/stop")
        assert r.status_code == 409 and r.json()["error"] == "1 job running"
        plan = c.get("/api/clusters/k3s/apps/n8n/plan").json()
        assert plan["blockers"] == ["1 job running"]


def test_stop_blocked_by_a_job_the_cache_has_not_seen_yet():
    """The pods are refreshed every 30 s: a job started since must still refuse the stop (read live)."""
    live = PodOps([_pod("worker-1", "n8n-worker", ns="n8n")])
    c, _ = _client(_settings(), _sources(job_running=False, live_ops=live))
    with c:
        r = c.post("/api/clusters/k3s/apps/n8n/stop")
        assert r.status_code == 409 and r.json()["error"] == "1 job running"
        assert live.calls == [("n8n", "app=n8n-worker")]
        assert c.get("/api/clusters/k3s/apps/n8n/plan").json()["blockers"] == ["1 job running"]
    assert HoldExecutor.runs == []


def test_stop_refused_when_jobs_cannot_be_checked():
    c, _ = _client(_settings(), _sources(live_ops=PodOps(fail=True)))
    with c:
        r = c.post("/api/clusters/k3s/apps/n8n/stop")
        assert r.status_code == 409 and "cannot check the running jobs" in r.json()["error"]
    assert HoldExecutor.runs == []


def test_an_app_off_that_became_protected_can_start():
    off = {ann.STATE: "off", ann.BY: "alex"}
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations=off)
    settings = _settings()
    settings.protected.append("immich")
    c, _ = _client(settings, sources)
    with c:
        assert c.post("/api/clusters/k3s/apps/immich/stop").status_code == 409
        r = c.post("/api/clusters/k3s/apps/immich/start")
        assert r.status_code == 202 and r.json() == {"state": "starting"}
    sources["k3s"].objects["Application"][0] = _app("immich", "immich")
    c, _ = _client(settings, sources)
    with c:
        assert c.post("/api/clusters/k3s/apps/immich/start").status_code == 409  # on: nothing to start


def test_start_waits_for_every_workload_kind():
    """Until the workloads are listed, the saved values are unknown: a start would restore nothing."""
    off = {ann.STATE: "off", ann.BY: "alex"}
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations=off)
    c, cache = _client(_settings(), sources)
    with c:
        cache.stores["k3s"].listed_kinds.discard("Deployment")
        r = c.post("/api/clusters/k3s/apps/immich/start")
        assert r.status_code == 409 and "not read yet" in r.json()["error"]
        assert c.get("/readyz").status_code == 503
    assert HoldExecutor.runs == []


def test_double_stop_409():
    c, cache = _client(_settings())
    with c:
        r = c.post(STOP)
        assert r.status_code == 202 and r.json() == {"state": "stopping"}
        assert cache.get("k3s", "immich").state == AppState.STOPPING  # the action runs in this process
        r = c.post(STOP)
        assert r.status_code == 409 and r.json()["error"] == "an action is already running"
        assert c.post("/api/clusters/k3s/apps/immich/start").status_code == 409
        (run,) = HoldExecutor.runs
        assert run[:5] == ("k3s", "immich", run[2], "anonymous", 300)
        assert run[2][0] == "annotate_app" and run[2][-1] == "wait_gone"
        assert run[5] == (0.0, 0, None)  # requests of its pods (none declared by the fake)
        c.portal.call(HoldExecutor.gate.set)
        for _ in range(50):
            if ("k3s", "immich") not in cache.running:
                break
            c.portal.call(asyncio.sleep, 0.01)
        assert ("k3s", "immich") not in cache.running


def test_start_uses_start_plan_and_timeout():
    off = {ann.STATE: "off", ann.BY: "alex"}
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations=off)
    c, _ = _client(_settings(), sources)
    with c:
        assert c.get("/api/clusters/k3s/apps/immich/plan").json()["steps"][0] == {
            "action": "annotate_app",
            "target": "",
            "value": "starting",
        }
        r = c.post("/api/clusters/k3s/apps/immich/start")
        assert r.status_code == 202 and r.json() == {"state": "starting"}
        (run,) = HoldExecutor.runs
        assert run[2][-1] == "clear_app" and run[4] == 600 and run[5] is None


def test_argocd_url():
    c, _ = _client(_settings())
    with c:
        apps = {(a["cluster"], a["name"]): a for a in c.get("/api/apps").json()}
        assert apps[("k3s", "immich")]["argocdUrl"] == "https://argocd.example.com/applications/argocd/immich"
        assert apps[("lab", "web")]["argocdUrl"] == ""
        immich = apps[("k3s", "immich")]
        assert immich["state"] == "on" and immich["kind"] == "simple" and immich["retry"] == ""
        assert set(immich) >= {
            "namespace",
            "reason",
            "by",
            "at",
            "error",
            "category",
            "ingressUrl",
            "pendingCommits",
            "resources",
        }
        assert immich["resources"]["podsExpected"] == 1


def test_interrupted_app_tells_what_to_retry():
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations={ann.STATE: "stopping"})
    c, _ = _client(_settings(), sources)
    with c:
        immich = next(a for a in c.get("/api/apps").json() if a["name"] == "immich")
        assert immich["state"] == "interrupted" and immich["retry"] == "stop"
        assert c.post(STOP).status_code == 202


def test_plan_clusters_and_nodes():
    c, _ = _client(_settings())
    with c:
        plan = c.get("/api/clusters/k3s/apps/immich/plan").json()
        assert [s["action"] for s in plan["steps"]][:2] == ["annotate_app", "pause_argo"]
        assert {"action": "scale", "target": "Deployment immich/immich", "value": 0} in plan["steps"]
        assert plan["blockers"] == [] and plan["freedCpu"] == 0.0 and plan["freedMem"] == 0
        protected = c.get("/api/clusters/k3s/apps/argocd/plan").json()
        assert protected["steps"] == [] and protected["blockers"]
        clusters = {x["name"]: x for x in c.get("/api/clusters").json()}
        assert clusters["k3s"]["reachable"] is True and clusters["k3s"]["error"] == ""
        assert clusters["k3s"]["cpuAlloc"] == 4.0 and clusters["k3s"]["memAlloc"] == 8 * 1024**3
        assert set(clusters["k3s"]) == {
            "name",
            "reachable",
            "error",
            "cpuAlloc",
            "memAlloc",
            "cpuReq",
            "memReq",
            "freedCpu",
            "freedMem",
        }
        (node,) = c.get("/api/clusters/k3s/nodes").json()
        assert node["name"] == "node-1" and node["memUsed"] is None and node["usedBlocks"] is None


def test_history_filtered():
    c, _ = _client(_settings(), history=FakeHistory())
    with c:
        assert [e["app"] for e in c.get("/api/history").json()] == ["immich", "web"]
        assert [e["app"] for e in c.get("/api/history?cluster=lab").json()] == ["web"]
        assert c.get("/api/history?user=alex").json()[0]["durationS"] == 12.0
    c, _ = _client(_settings())
    with c:
        assert c.get("/api/history").json() == []


def test_history_hides_invisible_clusters(secret_dir, monkeypatch):
    c, _ = _client(_bob(secret_dir, monkeypatch), history=FakeHistory())
    with c:
        assert [e["cluster"] for e in c.get("/api/history", auth=BOB).json()] == ["lab"]


def test_probes():
    sources = _sources()
    c, cache = _client(_settings(), sources)
    with c:
        assert c.get("/healthz").json() == {"status": "ok"}
        assert c.get("/readyz").status_code == 200
        cache.stores["lab"].listed_kinds.clear()
        r = c.get("/readyz")
        assert r.status_code == 503 and r.json() == {"ready": False}


def test_csrf_required_on_post():
    c, _ = _client(_settings())
    with c:
        r = c.post(STOP, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403
        r = c.post(STOP, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert HoldExecutor.runs == []
        assert c.post(STOP, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 202


def _read_event(lines):
    event = {}
    for line in lines:
        if line.startswith("event: "):
            event["event"] = line[7:]
        elif line.startswith("data: "):
            event["data"] = json.loads(line[6:])
        elif line == "" and event:
            return event
    return event


def test_sse_stream_sends_state_event():
    c, _ = _client(_settings())
    with c:
        with c.stream("GET", "/api/events") as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            lines = r.iter_lines()
            assert next(lines) == ": connected"
            assert c.post(STOP).status_code == 202
            event = _read_event(lines)
            assert event["event"] == "state"
            assert event["data"]["cluster"] == "k3s" and event["data"]["app"] == "immich"
            assert event["data"]["state"] == "stopping"


async def test_event_stream_filters_and_pings():
    hub = EventHub()
    stream = api.event_stream(hub, lambda c: c == "lab", ping=0.01)
    assert await anext(stream) == ": connected\n\n"
    assert await anext(stream) == ": ping\n\n"
    hub.publish({"type": "state", "cluster": "k3s", "app": "immich", "state": "off"})
    hub.publish({"type": "state", "cluster": "lab", "app": "web", "state": "off"})
    chunk = await anext(stream)
    assert chunk.startswith("event: state\n") and '"app": "web"' in chunk
    hub.publish({"type": "removed", "cluster": "lab", "app": "web"})
    assert (await anext(stream)).startswith("event: removed\n")
    await stream.aclose()
    assert hub._subscribers == {}


def test_pods_read_again_when_the_action_ends():
    """Not up to 30 seconds later: the counts of the app are right as soon as it is off."""
    c, cache = _client(_settings(), sources := _sources())
    with c:
        assert c.post(STOP).status_code == 202
        assert len(cache.pods("k3s", "immich")) == 1
        sources["k3s"].pods_list = []
        seen = []
        publish = cache.hub.publish
        cache.hub.publish = lambda event: (seen.append(len(cache.pods("k3s", "immich"))), publish(event))
        c.portal.call(HoldExecutor.gate.set)
        for _ in range(100):
            if ("k3s", "immich") not in cache.running:
                break
            c.portal.call(asyncio.sleep, 0.01)
        assert cache.pods("k3s", "immich") == []
        assert set(seen) == {0}  # the browsers are told once the counts are right


def test_action_ends_when_the_pods_cannot_be_read():
    c, cache = _client(_settings(), sources := _sources())
    with c:
        assert c.post(STOP).status_code == 202
        sources["k3s"].fail = RuntimeError("cluster unreachable")
        c.portal.call(HoldExecutor.gate.set)
        for _ in range(100):
            if ("k3s", "immich") not in cache.running:
                break
            c.portal.call(asyncio.sleep, 0.01)
        assert ("k3s", "immich") not in cache.running


def _annotated(state):
    return {ann.STATE: state, ann.BY: "alex", ann.AT: "2026-12-21T10:00:00Z"}


def test_summary():
    sources = _sources()
    freed = {ann.REQUESTS: requests_annotation(1.5, 2 * 1024**3)}
    k3s = [
        _app("immich", "immich", annotations=_annotated("off") | freed),
        _app("argocd", "argocd", workload="argocd-server"),
        _app("n8n", "n8n", annotations=_annotated("error")),
        _app("komga", "komga", annotations=_annotated("stopping")),  # no action runs: interrupted
    ]
    sources["k3s"].objects["Application"] = k3s
    c, cache = _client(_settings(), sources)
    cache.stores["lab"].reachable = False
    cache.running[("lab", "web")] = AppState.STARTING
    cache.rebuild("lab")
    with c:
        summary = c.get("/api/summary").json()
    assert summary == {
        "apps": 5,
        "on": 1,
        "off": 1,
        "busy": 1,
        "interrupted": 1,
        "error": 1,
        "freedMem": 2 * 1024**3,
        "freedCpu": 1.5,
        "clusters": 2,
        "clustersUnreachable": 1,
    }


def test_summary_only_counts_visible_clusters(secret_dir, monkeypatch):
    c, _ = _client(_bob(secret_dir, monkeypatch, permissions=()))
    with c:
        assert c.get("/api/summary").status_code == 401
        summary = c.get("/api/summary", auth=BOB).json()
    assert (summary["apps"], summary["on"], summary["clusters"]) == (1, 1, 1)
