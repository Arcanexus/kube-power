from unittest import mock

import pytest

from conftest import Crash, FakeOps
from kube_power import annotations as ann
from kube_power.classify import start_plan, stop_plan
from kube_power.model import App, AppKind, AppState, Workload
from kube_power.power import PowerExecutor

ALL_OPS: list[FakeOps] = []


@pytest.fixture
def ops(ops):
    ALL_OPS.append(ops)
    return ops


def _app(ops, name="immich", kind=AppKind.SIMPLE):
    """The App as the inventory would build it from the fake cluster."""
    workloads = []
    for (wkind, ns, wname), obj in ops.workloads.items():
        spec = obj["spec"]
        workloads.append(
            Workload(
                wkind,
                ns,
                wname,
                spec.get("replicas"),
                spec.get("suspend"),
                dict(obj["metadata"]["annotations"]),
                labels=dict(obj["metadata"]["labels"]),
            )
        )
    state = ann.state_of(ops.applications[name]["metadata"]["annotations"])
    return App("k3s", name, "argocd", kind, state, "", workloads)


def _executor(ops, clock):
    return PowerExecutor(ops, clock=clock, sleep=clock.sleep, now=lambda: "2026-12-21T16:00:00Z")


async def _stop(ops, clock, user="alex", timeout=300):
    app = _app(ops)
    return await _executor(ops, clock).run(app, stop_plan(app, None), user, timeout)


async def _start(ops, clock, user="alex", timeout=600):
    app = _app(ops)
    return await _executor(ops, clock).run(app, start_plan(app, None), user, timeout)


def _setup(ops):
    ops.add_application("immich")
    ops.add_workload("Deployment", "immich", "server", replicas=2)
    ops.add_workload("StatefulSet", "immich", "postgres", replicas=1)
    ops.add_workload("CronJob", "immich", "backup", suspend=False)


async def test_stop_then_start_round_trip(ops, clock):
    _setup(ops)
    assert await _stop(ops, clock) == AppState.OFF
    w = ops.workloads
    assert w[("Deployment", "immich", "server")]["spec"]["replicas"] == 0
    assert w[("StatefulSet", "immich", "postgres")]["spec"]["replicas"] == 0
    assert w[("CronJob", "immich", "backup")]["spec"]["suspend"] is True
    assert w[("Deployment", "immich", "server")]["metadata"]["annotations"][ann.REPLICAS] == "2"
    assert w[("StatefulSet", "immich", "postgres")]["metadata"]["annotations"][ann.REPLICAS] == "1"
    assert w[("CronJob", "immich", "backup")]["metadata"]["annotations"][ann.SUSPEND] == "false"
    application = ops.applications["immich"]
    assert application["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True, "enabled": False}
    annotations = application["metadata"]["annotations"]
    assert annotations[ann.STATE] == "off" and annotations[ann.BY] == "alex" and annotations[ann.AT] == "2026-12-21T16:00:00Z"

    assert await _start(ops, clock, user="sam") == AppState.ON
    assert w[("Deployment", "immich", "server")]["spec"]["replicas"] == 2
    assert w[("StatefulSet", "immich", "postgres")]["spec"]["replicas"] == 1
    assert w[("CronJob", "immich", "backup")]["spec"]["suspend"] is False
    for obj in [*w.values(), application]:
        assert not [k for k in obj["metadata"]["annotations"] if k.startswith(ann.PREFIX)]
    assert application["spec"]["syncPolicy"]["automated"]["enabled"] is True


async def test_chart_without_replicas_restored(ops, clock):
    # the chart sets no replicas: Argo CD's desired manifest has none, only the live object knows 3
    ops.add_application("immich")
    ops.add_workload("Deployment", "immich", "server", replicas=3)
    await _stop(ops, clock)
    assert await _start(ops, clock) == AppState.ON
    assert ops.workloads[("Deployment", "immich", "server")]["spec"]["replicas"] == 3


async def test_already_zero_stays_zero(ops, clock):
    ops.add_application("immich")
    ops.add_workload("Deployment", "immich", "idle", replicas=0)
    ops.add_workload("CronJob", "immich", "paused", suspend=True)
    await _stop(ops, clock)
    assert ops.workloads[("Deployment", "immich", "idle")]["metadata"]["annotations"][ann.REPLICAS] == "0"
    assert await _start(ops, clock) == AppState.ON
    assert ops.workloads[("Deployment", "immich", "idle")]["spec"]["replicas"] == 0
    assert ops.workloads[("CronJob", "immich", "paused")]["spec"]["suspend"] is True


async def test_retry_does_not_overwrite_saved_replicas(ops, clock):
    _setup(ops)
    ops.crash_after_patches = 2  # the annotation of the first workload, then its scale to 0: killed there
    with pytest.raises(Crash):
        await _stop(ops, clock)
    assert ops.workloads[("Deployment", "immich", "server")]["spec"]["replicas"] == 0
    assert ann.state_of(ops.applications["immich"]["metadata"]["annotations"]) == AppState.STOPPING
    assert await _stop(ops, clock) == AppState.OFF  # Retry
    assert ops.workloads[("Deployment", "immich", "server")]["metadata"]["annotations"][ann.REPLICAS] == "2"
    assert await _start(ops, clock) == AppState.ON
    assert ops.workloads[("Deployment", "immich", "server")]["spec"]["replicas"] == 2


async def test_retry_of_interrupted_start(ops, clock):
    _setup(ops)
    await _stop(ops, clock)
    ops.crash_after_patches = 1  # first restore done, then killed
    with pytest.raises(Crash):
        await _start(ops, clock)
    assert await _start(ops, clock) == AppState.ON
    assert ops.workloads[("Deployment", "immich", "server")]["spec"]["replicas"] == 2
    assert ops.workloads[("StatefulSet", "immich", "postgres")]["spec"]["replicas"] == 1


async def test_stop_timeout_sets_error(ops, clock):
    _setup(ops)
    ops.stuck_pods = True
    start = clock.now
    assert await _stop(ops, clock) == AppState.ERROR
    assert clock.now - start >= 300
    annotations = ops.applications["immich"]["metadata"]["annotations"]
    assert annotations[ann.STATE] == "error"
    assert "server-0" in annotations[ann.ERROR] and "postgres-0" in annotations[ann.ERROR]
    # the saved values stay: start brings the app back
    ops.stuck_pods = False
    assert await _start(ops, clock) == AppState.ON
    assert ops.workloads[("Deployment", "immich", "server")]["spec"]["replicas"] == 2


async def test_start_timeout_keeps_autosync_enabled(ops, clock):
    _setup(ops)
    await _stop(ops, clock)
    ops.healthy = False
    assert await _start(ops, clock) == AppState.ERROR
    application = ops.applications["immich"]
    assert application["spec"]["syncPolicy"]["automated"]["enabled"] is True
    assert application["metadata"]["annotations"][ann.STATE] == "error"
    assert "Synced and Healthy" in application["metadata"]["annotations"][ann.ERROR]


async def test_an_app_never_synced_starts_when_healthy(ops, clock):
    """OutOfSync at stop (a mutating webhook, a manual sync): Synced is not required at start."""
    _setup(ops)
    ops.out_of_sync = True
    assert await _stop(ops, clock) == AppState.OFF
    assert ops.applications["immich"]["metadata"]["annotations"][ann.SYNCED] == "false"
    assert await _start(ops, clock) == AppState.ON
    assert ann.SYNCED not in ops.applications["immich"]["metadata"]["annotations"]


async def test_an_app_synced_at_stop_must_be_synced_again(ops, clock):
    _setup(ops)
    assert await _stop(ops, clock) == AppState.OFF
    assert ops.applications["immich"]["metadata"]["annotations"][ann.SYNCED] == "true"
    ops.out_of_sync = True
    assert await _start(ops, clock) == AppState.ERROR
    assert "OutOfSync" in ops.applications["immich"]["metadata"]["annotations"][ann.ERROR]


async def test_a_retried_stop_keeps_the_first_sync_status(ops, clock):
    _setup(ops)
    ops.applications["immich"]["metadata"]["annotations"][ann.SYNCED] = "true"
    ops.out_of_sync = True  # paused by the first attempt, the app may drift
    assert await _stop(ops, clock) == AppState.OFF
    assert ops.applications["immich"]["metadata"]["annotations"][ann.SYNCED] == "true"


async def test_start_waits_for_ready_replicas(ops, clock):
    _setup(ops)
    await _stop(ops, clock)
    ops.ready = False
    assert await _start(ops, clock, timeout=60) == AppState.ERROR
    assert "server" in ops.applications["immich"]["metadata"]["annotations"][ann.ERROR]


async def test_autosync_paused_by_user_stays_paused(ops, clock):
    ops.add_application("immich", automated={"enabled": False})
    ops.add_workload("Deployment", "immich", "server", replicas=1)
    await _stop(ops, clock)
    await _start(ops, clock)
    assert ops.applications["immich"]["spec"]["syncPolicy"]["automated"] == {"enabled": False}


async def test_manual_sync_app_gets_no_automated_block(ops, clock):
    ops.add_application("immich", automated=False)
    ops.add_workload("Deployment", "immich", "server", replicas=1)
    assert await _stop(ops, clock) == AppState.OFF
    assert await _start(ops, clock) == AppState.ON
    assert ops.applications["immich"]["spec"]["syncPolicy"] == {}


async def test_api_error_sets_error_state(ops, clock):
    _setup(ops)
    with mock.patch.object(ops, "get_workload", side_effect=RuntimeError("403 Forbidden")):
        assert await _stop(ops, clock) == AppState.ERROR
    assert "403 Forbidden" in ops.applications["immich"]["metadata"]["annotations"][ann.ERROR]


async def test_operator_waits_for_operator_pods(ops, clock):
    from kube_power.config import OperatorRecipe

    ops.add_application("ascender")
    ops.add_workload("Deployment", "ascender", "operator", replicas=1, labels={"control-plane": "controller-manager"})
    ops.add_workload("Deployment", "ascender", "web", replicas=1)
    ops.add_workload("StatefulSet", "ascender", "postgres", replicas=1)
    recipe = OperatorRecipe(
        namespaces=["ascender"], operator_namespace="ascender", operator_selector="control-plane=controller-manager"
    )
    app = _app(ops, "ascender", AppKind.OPERATOR)
    assert await _executor(ops, clock).run(app, stop_plan(app, recipe), "alex", 300) == AppState.OFF
    patches = [c[3] for c in ops.calls if c[0] == "patch_workload" and "spec" in c[4]]
    assert patches == ["operator", "web", "postgres"]
    first_list = next(i for i, c in enumerate(ops.calls) if c[0] == "list_pods")
    web_patch = next(i for i, c in enumerate(ops.calls) if c[0] == "patch_workload" and c[3] == "web")
    assert first_list < web_patch  # waited for the operator's pods before touching what it manages
    app = _app(ops, "ascender", AppKind.OPERATOR)
    assert await _executor(ops, clock).run(app, start_plan(app, recipe), "alex", 600) == AppState.ON
    patches = [c[3] for c in ops.calls if c[0] == "patch_workload"][-3:]
    assert patches == ["postgres", "web", "operator"]


def test_no_delete_calls():
    """Across every test of this module (it runs last): no call deletes anything."""
    assert ALL_OPS
    for ops in ALL_OPS:
        assert not [c for c in ops.calls if "delete" in c[0] or c[0].startswith("remove")]
        for call in ops.calls:
            assert call[0] in {
                "get_application",
                "patch_application",
                "get_workload",
                "patch_workload",
                "list_pods",
                "create_event",
            }


def test_kubernetes_ops_paths():
    from kube_power.kubeops import MERGE_PATCH, KubernetesOps

    app_api, target_api = mock.Mock(), mock.Mock()
    target_api.sanitize_for_serialization.side_effect = lambda obj: {"obj": obj}
    with (
        mock.patch("kube_power.kubeops.client.CustomObjectsApi") as custom,
        mock.patch("kube_power.kubeops.client.AppsV1Api") as apps,
        mock.patch("kube_power.kubeops.client.BatchV1Api") as batch,
        mock.patch("kube_power.kubeops.client.CoreV1Api") as core,
        mock.patch("kube_power.kubeops.client.EventsV1Api") as events,
    ):
        ops = KubernetesOps(app_api, "argocd", target_api)
        ops.get_application("immich")
        custom.return_value.get_namespaced_custom_object.assert_called_with(
            "argoproj.io", "v1alpha1", "argocd", "applications", "immich"
        )
        custom.assert_called_with(app_api)
        ops.patch_application("immich", {"a": 1})
        custom.return_value.patch_namespaced_custom_object.assert_called_with(
            "argoproj.io", "v1alpha1", "argocd", "applications", "immich", {"a": 1}, _content_type=MERGE_PATCH
        )
        assert ops.get_workload("Deployment", "ns", "web") == {"obj": apps.return_value.read_namespaced_deployment.return_value}
        apps.assert_called_with(target_api)
        ops.get_workload("StatefulSet", "ns", "db")
        apps.return_value.read_namespaced_stateful_set.assert_called_with("db", "ns")
        ops.get_workload("CronJob", "ns", "backup")
        batch.return_value.read_namespaced_cron_job.assert_called_with("backup", "ns")

        ops.patch_workload("Deployment", "ns", "web", {"spec": {"replicas": 0}, "metadata": {"annotations": {"x": None}}})
        apps.return_value.patch_namespaced_deployment_scale.assert_called_with(
            "web", "ns", {"spec": {"replicas": 0}}, _content_type=MERGE_PATCH
        )
        apps.return_value.patch_namespaced_deployment.assert_called_with(
            "web", "ns", {"metadata": {"annotations": {"x": None}}}, _content_type=MERGE_PATCH
        )
        ops.patch_workload("StatefulSet", "ns", "db", {"spec": {"replicas": 1}})
        apps.return_value.patch_namespaced_stateful_set_scale.assert_called_with(
            "db", "ns", {"spec": {"replicas": 1}}, _content_type=MERGE_PATCH
        )
        ops.patch_workload("StatefulSet", "ns", "db", {"metadata": {"annotations": {"x": "1"}}})
        apps.return_value.patch_namespaced_stateful_set.assert_called_with(
            "db", "ns", {"metadata": {"annotations": {"x": "1"}}}, _content_type=MERGE_PATCH
        )
        ops.patch_workload("CronJob", "ns", "backup", {"spec": {"suspend": True}})
        batch.return_value.patch_namespaced_cron_job.assert_called_with(
            "backup", "ns", {"spec": {"suspend": True}}, _content_type=MERGE_PATCH
        )
        with pytest.raises(ValueError, match="DaemonSet"):
            ops.patch_workload("DaemonSet", "ns", "x", {})

        core.return_value.list_namespaced_pod.return_value.items = ["p"]
        assert ops.list_pods("ns", "app=web") == [{"obj": "p"}]
        core.return_value.list_namespaced_pod.assert_called_with("ns", label_selector="app=web")

        involved = {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"name": "immich", "namespace": "argocd", "uid": "u"},
        }
        ops.create_event(involved, "Stopped", "stopped by alex")
        (namespace, body), _ = events.return_value.create_namespaced_event.call_args
        assert namespace == "argocd" and body.reason == "Stopped" and body.note == "stopped by alex"
        assert body.regarding.name == "immich" and body.reporting_controller == "power.arcanexus.com/kube-power"
        events.assert_called_with(app_api)


async def test_stop_saves_freed_requests(ops, clock):
    import json

    _setup(ops)
    app = _app(ops)
    executor = _executor(ops, clock)
    assert await executor.run(app, stop_plan(app, None), "alex", 300, freed=(1.5, 2048)) == AppState.OFF
    assert json.loads(ops.applications["immich"]["metadata"]["annotations"][ann.REQUESTS]) == {"cpu": 1.5, "mem": 2048}
    # a retry of an interrupted stop keeps what the first one saved (the pods are already gone)
    app = _app(ops)
    await executor.run(app, stop_plan(app, None), "alex", 300, freed=(0, 0))
    assert json.loads(ops.applications["immich"]["metadata"]["annotations"][ann.REQUESTS])["cpu"] == 1.5


class RecordingHistory:
    def __init__(self, fail=False):
        self.entries, self.fail = [], fail

    def add(self, entry):
        if self.fail:
            raise RuntimeError("configmap forbidden")
        self.entries.append(entry)


async def test_history_event_and_log(ops, clock, caplog):
    import json
    import logging

    from kube_power import logger

    _setup(ops)
    ops.applications["immich"]["metadata"]["uid"] = "u-1"
    history = RecordingHistory()
    executor = PowerExecutor(ops, clock=clock, sleep=clock.sleep, now=lambda: "2026-12-21T16:00:00Z", history=history)
    app = _app(ops)
    caplog.set_level(logging.INFO, logger="kube_power.power")
    assert await executor.run(app, stop_plan(app, None), "alex", 300) == AppState.OFF
    (entry,) = history.entries
    assert (entry.cluster, entry.app, entry.action, entry.user, entry.result) == ("k3s", "immich", "stop", "alex", "off")
    assert entry.at == "2026-12-21T16:00:00Z" and entry.duration_s >= 0
    involved, reason, message = ops.events[-1]
    assert involved["metadata"]["uid"] == "u-1" and reason == "Stopped" and "alex" in message
    record = next(r for r in caplog.records if getattr(r, "event", "") == "power")
    line = json.loads(logger.JsonFormatter().format(record))
    assert line["event"] == "power" and line["action"] == "stop" and line["cluster"] == "k3s" and line["result"] == "off"

    ops.healthy = False
    app = _app(ops)
    assert await executor.run(app, start_plan(app, None), "sam", 10) == AppState.ERROR
    assert history.entries[-1].result == "error" and history.entries[-1].action == "start"
    assert ops.events[-1][1] == "StartFailed"


async def test_history_failure_does_not_fail_the_action(ops, clock):
    _setup(ops)
    executor = PowerExecutor(ops, clock=clock, sleep=clock.sleep, history=RecordingHistory(fail=True))
    app = _app(ops)
    with mock.patch.object(ops, "create_event", side_effect=RuntimeError("events forbidden")):
        assert await executor.run(app, stop_plan(app, None), "alex", 300) == AppState.OFF


async def test_a_failed_start_leaves_no_autosync_mark(ops, clock):
    """Auto-sync is back on: the mark would turn it on again after someone paused it."""
    _setup(ops)
    await _stop(ops, clock)
    ops.healthy = False
    assert await _start(ops, clock) == AppState.ERROR
    application = ops.applications["immich"]
    assert ann.AUTOSYNC not in application["metadata"]["annotations"]
    application["spec"]["syncPolicy"]["automated"]["enabled"] = False  # someone, to look at the app
    ops.healthy = True
    assert await _start(ops, clock) == AppState.ON
    assert application["spec"]["syncPolicy"]["automated"]["enabled"] is False


async def test_stop_fails_at_once_when_argo_cd_does_not_keep_the_pause(ops, clock):
    """Argo CD before 3.1: the field is unknown and dropped, Argo CD would start the app again."""
    _setup(ops)
    ops.drops_pause = True
    start = clock.now
    assert await _stop(ops, clock) == AppState.ERROR
    assert clock.now == start
    annotations = ops.applications["immich"]["metadata"]["annotations"]
    assert "Argo CD 3.1" in annotations[ann.ERROR] and ann.AUTOSYNC not in annotations
    assert not [c for c in ops.calls if c[0] == "patch_workload"]  # nothing was turned off
