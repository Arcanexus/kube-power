import pytest

from kube_power.classify import Step, blockers, classify, start_plan, stop_plan
from kube_power.config import OperatorRecipe, Settings
from kube_power.model import App, AppKind, AppState, Workload


def _settings(**kw):
    s = Settings(**kw)
    s.protected = ["argocd", "kube-power", *s.protected]
    return s


def _res(*kinds):
    return [{"kind": k, "namespace": "ns", "name": f"{k.lower()}-1", "group": ""} for k in kinds]


def test_protected_wins():
    assert classify("argocd", _res("Deployment", "DaemonSet"), _settings()) == (AppKind.PROTECTED, "protected")


def test_daemonset_unstoppable():
    assert classify("node-exporter", _res("DaemonSet", "Deployment"), _settings()) == (AppKind.UNSTOPPABLE, "DaemonSet")


def test_hpa_unstoppable():
    assert classify("web", _res("Deployment", "HorizontalPodAutoscaler"), _settings()) == (AppKind.UNSTOPPABLE, "HPA")


def test_operator_and_simple():
    settings = _settings(operators={"ascender": OperatorRecipe(namespaces=["ascender"])})
    assert classify("ascender", _res("Deployment"), settings) == (AppKind.OPERATOR, "")
    assert classify("immich", _res("Deployment", "StatefulSet", "CronJob"), settings) == (AppKind.SIMPLE, "")


def _w(kind, name, ns="ns", replicas=None, suspend=None, annotations=None, labels=None, in_app=True):
    if kind in ("Deployment", "StatefulSet") and replicas is None:
        replicas = 1
    return Workload(kind, ns, name, replicas, suspend, annotations or {}, labels=labels or {}, in_app=in_app)


def _app(workloads, kind=AppKind.SIMPLE, state=AppState.ON, name="immich"):
    return App("k3s", name, "argocd", kind, state, "", workloads)


def test_simple_stop_plan_order():
    dep, sts, cron = _w("Deployment", "web", replicas=2), _w("StatefulSet", "db"), _w("CronJob", "backup", suspend=False)
    steps = stop_plan(_app([cron, dep, sts]), None)
    assert steps == [
        Step("annotate_app", value="stopping"),
        Step("pause_argo"),
        Step("scale", dep, 0),
        Step("scale", sts, 0),
        Step("suspend", cron, True),
        Step("wait_gone"),
    ]


RECIPE = OperatorRecipe(
    namespaces=["ascender"], operator_namespace="ascender", operator_selector="control-plane=controller-manager"
)


def _operator_app():
    operator = _w("Deployment", "ascender-operator", "ascender", labels={"control-plane": "controller-manager"})
    web = _w("Deployment", "ascender-web", "ascender", in_app=False)
    task = _w("Deployment", "ascender-task", "ascender", in_app=False)
    db = _w("StatefulSet", "ascender-postgres", "ascender", in_app=False)
    return operator, web, task, db, _app([web, db, operator, task], kind=AppKind.OPERATOR, name="ascender")


def test_operator_stop_plan_order():
    operator, web, task, db, app = _operator_app()
    steps = stop_plan(app, RECIPE)
    assert steps == [
        Step("annotate_app", value="stopping"),
        Step("pause_argo"),
        Step("scale", operator, 0),
        Step("wait_gone", operator),
        Step("scale", web, 0),
        Step("scale", task, 0),
        Step("scale", db, 0),
        Step("wait_gone"),
    ]


def test_operator_without_selector_is_the_apps_own_workload():
    operator, web, task, db, app = _operator_app()
    recipe = OperatorRecipe(namespaces=["ascender"], operator_namespace="ascender")
    steps = stop_plan(app, recipe)
    assert steps[2] == Step("scale", operator, 0)  # the only Deployment of the Application's own resources


def test_operator_start_plan_order():
    def saved(w, n):
        return Workload(
            w.kind, w.namespace, w.name, 0, None, {"power.arcanexus.com/replicas": str(n)}, labels=w.labels, in_app=w.in_app
        )

    operator, web, task, db, _ = _operator_app()
    app = _app([saved(web, 1), saved(db, 1), saved(operator, 1), saved(task, 2)], kind=AppKind.OPERATOR, name="ascender")
    steps = start_plan(app, RECIPE)
    assert [(s.action, s.target.name if s.target else None, s.value) for s in steps] == [
        ("annotate_app", None, "starting"),
        ("scale", "ascender-postgres", 1),
        ("scale", "ascender-web", 1),
        ("scale", "ascender-task", 2),
        ("scale", "ascender-operator", 1),
        ("resume_argo", None, None),
        ("wait_healthy", None, None),
        ("clear_app", None, None),
    ]


def test_start_restores_annotated_values():
    three = _w("Deployment", "a", replicas=0, annotations={"power.arcanexus.com/replicas": "3"})
    zero = _w("Deployment", "b", replicas=0, annotations={"power.arcanexus.com/replicas": "0"})
    cron = _w("CronJob", "c", suspend=True, annotations={"power.arcanexus.com/suspend": "true"})
    cron_was_on = _w("CronJob", "d", suspend=True, annotations={"power.arcanexus.com/suspend": "false"})
    untouched = _w("StatefulSet", "e", replicas=2)  # no saved value: left as it is (Argo CD syncs it)
    steps = start_plan(_app([three, zero, cron, cron_was_on, untouched], state=AppState.OFF), None)
    assert steps == [
        Step("annotate_app", value="starting"),
        Step("scale", three, 3),
        Step("scale", zero, 0),
        Step("suspend", cron, True),
        Step("suspend", cron_was_on, False),
        Step("resume_argo"),
        Step("wait_healthy"),
        Step("clear_app"),
    ]


def test_simple_start_statefulsets_first():
    dep = _w("Deployment", "web", replicas=0, annotations={"power.arcanexus.com/replicas": "1"})
    sts = _w("StatefulSet", "db", replicas=0, annotations={"power.arcanexus.com/replicas": "1"})
    steps = start_plan(_app([dep, sts]), None)
    assert [s.target.name for s in steps if s.action == "scale"] == ["db", "web"]


@pytest.mark.parametrize("kind", [AppKind.PROTECTED, AppKind.UNSTOPPABLE])
def test_no_stop_plan_for_apps_without_switch(kind):
    with pytest.raises(ValueError, match="no switch"):
        stop_plan(_app([], kind=kind), None)


@pytest.mark.parametrize("kind", [AppKind.PROTECTED, AppKind.UNSTOPPABLE])
def test_an_app_off_that_lost_its_switch_can_still_start(kind):
    """Protected or given an HPA after its stop: it must not stay off for good."""
    web = _w("Deployment", "web", replicas=0, annotations={"power.arcanexus.com/replicas": "2"})
    steps = start_plan(_app([web], kind=kind, state=AppState.OFF), None)
    assert Step("scale", web, 2) in steps and steps[-1] == Step("clear_app")


def test_apps_in_protected_namespaces_are_protected():
    """kube-power and Argo CD are protected by where they run, whatever their Application is called."""
    settings = _settings()
    settings.protected_namespaces = ["argocd", "kube-power"]
    argo = [{"kind": "StatefulSet", "namespace": "argocd", "name": "argocd-application-controller", "group": "apps"}]
    assert classify("argo-cd", argo, settings) == (AppKind.PROTECTED, "protected")
    power = [{"kind": "Deployment", "namespace": "kube-power", "name": "kube-power", "group": "apps"}]
    assert classify("kube-power-lab", power, settings) == (AppKind.PROTECTED, "protected")
    assert classify("immich", _res("Deployment"), settings) == (AppKind.SIMPLE, "")


def _pod(ns, labels, phase="Running"):
    return {"metadata": {"namespace": ns, "name": "p", "labels": labels}, "status": {"phase": phase}}


def test_blocked_by_job_pods():
    recipe = OperatorRecipe(namespaces=["ascender"], block_if_pods="ansible-awx-job-id")
    app = _app([], kind=AppKind.OPERATOR, name="ascender")
    assert blockers(app, [_pod("ascender", {"ansible-awx-job-id": "42"})], recipe) == ["1 job running"]
    two = [_pod("ascender", {"ansible-awx-job-id": "1"}), _pod("ascender", {"ansible-awx-job-id": "2"}, "Pending")]
    assert blockers(app, two, recipe) == ["2 jobs running"]
    assert blockers(app, [_pod("ascender", {"ansible-awx-job-id": "1"}, "Succeeded")], recipe) == []
    assert blockers(app, [_pod("other", {"ansible-awx-job-id": "1"})], recipe) == []
    assert blockers(app, [_pod("ascender", {"app": "web"})], recipe) == []
    assert blockers(app, [], None) == []


def test_blocked_by_key_value_selector():
    recipe = OperatorRecipe(namespaces=["awx"], block_if_pods="job=running")
    app = _app([], kind=AppKind.OPERATOR, name="awx")
    assert blockers(app, [_pod("awx", {"job": "running"})], recipe) == ["1 job running"]
    assert blockers(app, [_pod("awx", {"job": "done"})], recipe) == []


def test_blocked_while_changing():
    app = _app([], state=AppState.STOPPING)
    assert blockers(app, [], None) == ["an action is already running"]


def test_blocked_by_a_different_from_selector():
    recipe = OperatorRecipe(namespaces=["awx"], block_if_pods="job,phase!=done")
    app = _app([], kind=AppKind.OPERATOR, name="awx")
    assert blockers(app, [_pod("awx", {"job": "1", "phase": "work"})], recipe) == ["1 job running"]
    assert blockers(app, [_pod("awx", {"job": "1", "phase": "done"})], recipe) == []
