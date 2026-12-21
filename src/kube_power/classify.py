"""Pure decisions: the kind of an app, the steps to stop and start it, and what blocks a stop."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from kube_power import annotations as ann
from kube_power.config import OperatorRecipe, Settings
from kube_power.model import SCALED_KINDS, SUSPENDED_KIND, App, AppKind, AppState, Workload

# Resources that make an app unstoppable, and the reason shown for each.
UNSTOPPABLE = {"DaemonSet": "DaemonSet", "HorizontalPodAutoscaler": "HPA"}
# Pods counted as a running job by an operator recipe's blockIfPods.
ACTIVE_PHASES = ("Pending", "Running")

Action = Literal["pause_argo", "resume_argo", "scale", "suspend", "wait_gone", "wait_healthy", "annotate_app", "clear_app"]


@dataclass(frozen=True)
class Step:
    action: Action
    target: Workload | None = None
    value: int | bool | str | None = None


def classify(name: str, resources: list[dict], settings: Settings) -> tuple[AppKind, str]:
    """The kind of an Application from its name and status.resources, with the reason for no switch."""
    if name in settings.protected or any(r.get("namespace") in settings.protected_namespaces for r in resources):
        return AppKind.PROTECTED, "protected"
    kinds = {r.get("kind") for r in resources}
    for kind, reason in UNSTOPPABLE.items():
        if kind in kinds:
            return AppKind.UNSTOPPABLE, reason
    if name in settings.operators:
        return AppKind.OPERATOR, ""
    return AppKind.SIMPLE, ""


def _matches(labels: dict[str, str], selector: str) -> bool:
    """Equality-based label selector: `a=b,c` (c: the key exists)."""
    for term in filter(None, (t.strip() for t in selector.split(","))):
        key, sep, value = term.partition("=")
        key, value = key.rstrip("!=").strip(), value.lstrip("=").strip()
        if key not in labels or (sep and labels[key] != value):
            return False
    return True


def operator_of(app: App, recipe: OperatorRecipe) -> list[Workload]:
    """The operator workloads of an app: those of the recipe's kind and namespace matching its selector, or
    without selector the ones of that kind and namespace among the Application's own resources."""
    candidates = [w for w in app.workloads if w.kind == recipe.operator_kind and w.namespace == recipe.operator_namespace]
    if recipe.operator_selector:
        return [w for w in candidates if _matches(w.labels, recipe.operator_selector)]
    return [w for w in candidates if w.in_app]


def _check_switch(app: App) -> None:
    if not app.switchable:
        raise ValueError(f"{app.name} has no switch ({app.kind}: {app.reason})")


def _by_kind(workloads: list[Workload], *kinds: str) -> list[Workload]:
    return [w for k in kinds for w in workloads if w.kind == k]


def stop_plan(app: App, recipe: OperatorRecipe | None) -> list[Step]:
    """Annotate, pause auto-sync, then everything to 0 (the operator first, waiting for its pods to go), then
    wait for the last pod. Each scale saves the previous value on the workload (done by the executor)."""
    _check_switch(app)
    steps = [Step("annotate_app", value=AppState.STOPPING.value), Step("pause_argo")]
    workloads = app.workloads
    if recipe is not None:
        operators = operator_of(app, recipe)
        for operator in operators:
            steps += [Step("scale", operator, 0), Step("wait_gone", operator)]
        workloads = [w for w in workloads if w not in operators]
    steps += [Step("scale", w, 0) for w in _by_kind(workloads, *SCALED_KINDS)]
    steps += [Step("suspend", w, True) for w in _by_kind(workloads, SUSPENDED_KIND)]
    return [*steps, Step("wait_gone")]


def _restore(workload: Workload) -> Step | None:
    if workload.kind == SUSPENDED_KIND:
        suspend = ann.saved_suspend(workload.annotations)
        return None if suspend is None else Step("suspend", workload, suspend)
    replicas = ann.saved_replicas(workload.annotations)
    return None if replicas is None else Step("scale", workload, replicas)


def start_plan(app: App, recipe: OperatorRecipe | None) -> list[Step]:
    """Annotate, put the saved values back (StatefulSets first, then Deployments, then the operator, then the
    CronJobs), resume auto-sync, wait for Synced and Healthy, then remove the Application's annotations.
    A workload without a saved value is left as it is: Argo CD syncs it. No switch check: an app stopped
    before it became protected or unstoppable must still come back (the API only starts an app not on)."""
    operators = operator_of(app, recipe) if recipe is not None else []
    others = [w for w in app.workloads if w not in operators]
    ordered = [*_by_kind(others, "StatefulSet", "Deployment"), *operators, *_by_kind(others, SUSPENDED_KIND)]
    restores = [step for w in ordered if (step := _restore(w)) is not None]
    return [
        Step("annotate_app", value=AppState.STARTING.value),
        *restores,
        Step("resume_argo"),
        Step("wait_healthy"),
        Step("clear_app"),
    ]


def blockers(app: App, pods: list[dict], recipe: OperatorRecipe | None) -> list[str]:
    """Why a stop is refused now: an action already running, or the pods of a running job (blockIfPods)."""
    if app.state in (AppState.STOPPING, AppState.STARTING):
        return ["an action is already running"]
    if recipe is None or not recipe.block_if_pods:
        return []
    running = [
        p
        for p in pods
        if (p.get("metadata") or {}).get("namespace") in recipe.namespaces
        and (p.get("status") or {}).get("phase") in ACTIVE_PHASES
        and _matches((p.get("metadata") or {}).get("labels") or {}, recipe.block_if_pods)
    ]
    if not running:
        return []
    return [f"{len(running)} job{'s' if len(running) > 1 else ''} running"]
