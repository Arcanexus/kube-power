"""Builds App objects from Argo CD Applications, the workloads and the pods of a cluster (pure)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from kube_power import annotations as ann
from kube_power.classify import classify
from kube_power.config import OperatorRecipe, Settings
from kube_power.model import SCALED_KINDS, SUSPENDED_KIND, App, AppState, Workload

WEB_ADDRESS = re.compile(r"https?://", re.I)
WORKLOAD_KINDS = (*SCALED_KINDS, SUSPENDED_KIND)


def _meta(obj: dict) -> dict:
    return obj.get("metadata") or {}


def workload_from(obj: dict, in_app: bool = True) -> Workload:
    meta, spec, status = _meta(obj), obj.get("spec") or {}, obj.get("status") or {}
    kind = obj.get("kind", "")
    return Workload(
        kind=kind,
        namespace=meta.get("namespace", ""),
        name=meta.get("name", ""),
        replicas=spec.get("replicas", 1) if kind in SCALED_KINDS else None,
        suspend=bool(spec.get("suspend")) if kind == SUSPENDED_KIND else None,
        annotations=dict(meta.get("annotations") or {}),
        ready=status.get("readyReplicas") or 0,
        labels=dict(meta.get("labels") or {}),
        in_app=in_app,
        selector=dict((spec.get("selector") or {}).get("matchLabels") or {}) if kind in SCALED_KINDS else {},
    )


def by_key(objects: Iterable[dict]) -> dict[tuple, dict]:
    """The objects by (kind, namespace, name): made once for all the Applications of a cluster."""
    return {(o.get("kind"), _meta(o).get("namespace", ""), _meta(o).get("name")): o for o in objects}


def workloads_of(application: dict, objects: dict[tuple, dict], recipe: OperatorRecipe | None) -> list[Workload]:
    """The workloads of an Application: the Deployments, StatefulSets and CronJobs of its status.resources,
    in that order, and with an operator recipe every other one of the recipe's namespaces."""
    resources = (application.get("status") or {}).get("resources") or []
    wanted = [(r.get("kind"), r.get("namespace") or "", r.get("name")) for r in resources if r.get("kind") in WORKLOAD_KINDS]
    workloads = [workload_from(objects[key]) for key in wanted if key in objects]
    if recipe is not None:
        known = set(wanted)
        for kind in WORKLOAD_KINDS:
            for key, obj in objects.items():
                if key[0] == kind and key[1] in recipe.namespaces and key not in known:
                    workloads.append(workload_from(obj, in_app=False))
    return workloads


def _pending_commits(application: dict, state: AppState) -> int:
    """1 when git moved while the app is off (applied on start), else 0."""
    if state != AppState.OFF:
        return 0
    status = application.get("status") or {}
    wanted = (status.get("sync") or {}).get("revision")
    applied = ((status.get("operationState") or {}).get("syncResult") or {}).get("revision")
    return int(bool(wanted and applied and wanted != applied))


def build_app(cluster: str, application: dict, workloads: list[Workload], settings: Settings) -> App:
    meta, status = _meta(application), application.get("status") or {}
    annotations = meta.get("annotations") or {}
    name = meta.get("name", "")
    kind, reason = classify(name, status.get("resources") or [], settings)
    state = ann.state_of(annotations)
    # an annotation of any resource can add one to the list: never a link that runs something (javascript:)
    urls = [u for u in (status.get("summary") or {}).get("externalURLs") or [] if WEB_ADDRESS.match(str(u))]
    return App(
        cluster=cluster,
        name=name,
        namespace=meta.get("namespace", ""),
        kind=kind,
        state=state,
        reason=reason,
        workloads=workloads,
        by=annotations.get(ann.BY, ""),
        at=annotations.get(ann.AT, ""),
        error=annotations.get(ann.ERROR, ""),
        category=(meta.get("labels") or {}).get(ann.CATEGORY, ""),
        ingress_url=urls[0] if urls else "",
        pending_commits=_pending_commits(application, state),
    )


def pods_of(workloads: list[Workload], pods: list[dict]) -> list[dict]:
    """The pods of these workloads: matching a Deployment or StatefulSet selector, or run by a Job of a CronJob
    (Jobs are named <cronjob>-<schedule time>)."""
    found = []
    for pod in pods:
        meta = _meta(pod)
        labels = meta.get("labels") or {}
        jobs = [o.get("name", "") for o in meta.get("ownerReferences") or [] if o.get("kind") == "Job"]
        for w in workloads:
            if w.namespace != meta.get("namespace"):
                continue
            if w.kind == SUSPENDED_KIND:
                matched = any(job.startswith(f"{w.name}-") for job in jobs)
            else:
                matched = bool(w.selector) and all(labels.get(k) == v for k, v in w.selector.items())
            if matched:
                found.append(pod)
                break
    return found
