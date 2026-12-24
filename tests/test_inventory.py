import copy
import json
from pathlib import Path

from kube_power import annotations as ann
from kube_power.config import OperatorRecipe, Settings
from kube_power.inventory import build_app, by_key, pods_of, workload_from, workloads_of
from kube_power.model import AppKind, AppState

DATA = Path(__file__).parent / "data"


def _application():
    return json.loads((DATA / "application-immich.json").read_text())


def _settings(**kw):
    settings = Settings(**kw)
    settings.protected = ["argocd", "kube-power", *settings.protected]
    return settings


def _obj(kind, ns, name, replicas=1, suspend=None, annotations=None, labels=None, ready=None):
    spec = {"suspend": bool(suspend)} if kind == "CronJob" else {"replicas": replicas, "selector": {"matchLabels": {"app": name}}}
    status = {} if kind == "CronJob" else {"readyReplicas": replicas if ready is None else ready}
    meta = {"name": name, "namespace": ns, "annotations": annotations or {}, "labels": labels or {}}
    return {"kind": kind, "metadata": meta, "spec": spec, "status": status}


CLUSTER_OBJECTS = [
    _obj("Deployment", "immich", "immich-server", replicas=2),
    _obj("StatefulSet", "immich", "immich-postgres"),
    _obj("CronJob", "immich", "immich-backup"),
    _obj("Deployment", "immich", "not-in-app"),
    _obj("Deployment", "other", "web"),
]


def test_workload_from():
    w = workload_from(_obj("Deployment", "immich", "s", replicas=3, ready=2, annotations={ann.REPLICAS: "3"}, labels={"a": "b"}))
    assert (w.kind, w.namespace, w.name, w.replicas, w.ready, w.suspend) == ("Deployment", "immich", "s", 3, 2, None)
    assert w.annotations == {ann.REPLICAS: "3"} and w.labels == {"a": "b"} and w.in_app
    cron = workload_from(_obj("CronJob", "immich", "c", suspend=True), in_app=False)
    assert cron.suspend is True and cron.replicas is None and not cron.in_app


def test_build_app_from_application():
    application = _application()
    workloads = workloads_of(application, by_key(CLUSTER_OBJECTS), None)
    app = build_app("k3s", application, workloads, _settings())
    assert (app.cluster, app.name, app.namespace) == ("k3s", "immich", "argocd")
    assert app.kind == AppKind.SIMPLE and app.state == AppState.ON
    assert [w.name for w in app.workloads] == ["immich-server", "immich-postgres", "immich-backup"]
    assert app.category == "Photos"
    assert app.ingress_url == "https://photos.example.com/"
    assert app.pending_commits == 0


def test_build_app_annotations():
    application = _application()
    application["metadata"]["annotations"] = {
        ann.STATE: "error",
        ann.BY: "alex",
        ann.AT: "2026-12-21T16:00:00Z",
        ann.ERROR: "boom",
    }
    app = build_app("k3s", application, [], _settings())
    assert (app.state, app.by, app.at, app.error) == (AppState.ERROR, "alex", "2026-12-21T16:00:00Z", "boom")


def test_build_app_kinds():
    application = _application()
    assert build_app("k3s", application, [], _settings(protected=["immich"])).kind == AppKind.PROTECTED
    application["status"]["resources"].append({"group": "apps", "kind": "DaemonSet", "namespace": "immich", "name": "x"})
    app = build_app("k3s", application, [], _settings())
    assert (app.kind, app.reason) == (AppKind.UNSTOPPABLE, "DaemonSet")


def test_pending_commits_when_off():
    application = _application()
    application["metadata"]["annotations"] = {ann.STATE: "off"}
    application["status"]["sync"]["revision"] = "def456"
    assert build_app("k3s", application, [], _settings()).pending_commits == 1
    on = copy.deepcopy(application)
    on["metadata"]["annotations"] = {}
    assert build_app("k3s", on, [], _settings()).pending_commits == 0
    same = copy.deepcopy(application)
    same["status"]["sync"]["revision"] = "abc123"
    assert build_app("k3s", same, [], _settings()).pending_commits == 0
    no_operation = copy.deepcopy(application)
    del no_operation["status"]["operationState"]
    assert build_app("k3s", no_operation, [], _settings()).pending_commits == 0


def test_no_ingress_url():
    application = _application()
    del application["status"]["summary"]
    assert build_app("k3s", application, [], _settings()).ingress_url == ""


def test_operator_workloads_include_recipe_namespaces():
    application = _application()
    application["metadata"]["name"] = "ascender"
    application["status"]["resources"] = [{"group": "apps", "kind": "Deployment", "namespace": "ascender", "name": "operator"}]
    objects = [
        _obj("Deployment", "ascender", "operator"),
        _obj("Deployment", "ascender", "ascender-web"),
        _obj("StatefulSet", "ascender", "ascender-postgres"),
        _obj("Deployment", "elsewhere", "x"),
    ]
    recipe = OperatorRecipe(namespaces=["ascender"], operator_namespace="ascender")
    workloads = workloads_of(application, by_key(objects), recipe)
    assert [(w.name, w.in_app) for w in workloads] == [("operator", True), ("ascender-web", False), ("ascender-postgres", False)]


def _pod(ns, name, labels, phase="Running", ready=True, owner_job=None):
    meta = {"name": name, "namespace": ns, "labels": labels}
    if owner_job:
        meta["ownerReferences"] = [{"kind": "Job", "name": owner_job}]
    return {
        "metadata": meta,
        "status": {"phase": phase, "containerStatuses": [{"ready": ready}]},
        "spec": {"containers": []},
    }


def test_pods_of_app():
    workloads = workloads_of(_application(), by_key(CLUSTER_OBJECTS), None)
    pods = [
        _pod("immich", "server-1", {"app": "immich-server"}),
        _pod("immich", "pg-0", {"app": "immich-postgres"}),
        _pod("immich", "backup-1", {"batch.kubernetes.io/job-name": "immich-backup-2901"}, owner_job="immich-backup-2901"),
        _pod("immich", "other", {"app": "not-in-app"}),
        _pod("other", "server-x", {"app": "immich-server"}),
    ]
    assert [p["metadata"]["name"] for p in pods_of(workloads, pods)] == ["server-1", "pg-0", "backup-1"]
