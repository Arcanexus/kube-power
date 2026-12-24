"""The Kubernetes operations kube-power needs, and nothing else: no delete, no create but Events.

Applications are read and patched on the cluster holding them (its own Argo CD, or a central one);
workloads and pods on the target cluster.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Protocol

from kubernetes import client

MERGE_PATCH = "application/merge-patch+json"
ARGO_GROUP, ARGO_VERSION, ARGO_PLURAL = "argoproj.io", "v1alpha1", "applications"
REPORTER = "power.arcanexus.com/kube-power"


def explain(exc: BaseException) -> str:
    """An error in one line: of a refused request, the status and the message of Kubernetes, without its headers."""
    if not isinstance(exc, client.ApiException):
        return str(exc) or exc.__class__.__name__
    try:
        message = json.loads(exc.body)["message"]
    except (KeyError, TypeError, ValueError):
        message = ""
    status = " ".join(str(part) for part in (exc.status, exc.reason) if part)
    return ": ".join(part for part in (status, message) if part) or exc.__class__.__name__


class KubeOps(Protocol):
    def get_application(self, name: str) -> dict: ...

    def patch_application(self, name: str, patch: dict) -> None: ...

    def get_workload(self, kind: str, ns: str, name: str) -> dict: ...

    def patch_workload(self, kind: str, ns: str, name: str, patch: dict) -> None: ...

    def list_pods(self, ns: str, selector: str = "") -> list[dict]: ...

    def create_event(self, involved: dict, reason: str, message: str) -> None: ...


class KubernetesOps:
    """KubeOps on real clusters. Every patch is a JSON merge patch (a null value removes an annotation)."""

    def __init__(self, app_api: client.ApiClient, app_namespace: str, target_api: client.ApiClient):
        self.app_api, self.app_namespace, self.target_api = app_api, app_namespace, target_api

    def _dict(self, obj) -> dict:
        return self.target_api.sanitize_for_serialization(obj)

    def get_application(self, name: str) -> dict:
        return client.CustomObjectsApi(self.app_api).get_namespaced_custom_object(
            ARGO_GROUP, ARGO_VERSION, self.app_namespace, ARGO_PLURAL, name
        )

    def patch_application(self, name: str, patch: dict) -> None:
        client.CustomObjectsApi(self.app_api).patch_namespaced_custom_object(
            ARGO_GROUP, ARGO_VERSION, self.app_namespace, ARGO_PLURAL, name, patch, _content_type=MERGE_PATCH
        )

    def get_workload(self, kind: str, ns: str, name: str) -> dict:
        if kind == "Deployment":
            return self._dict(client.AppsV1Api(self.target_api).read_namespaced_deployment(name, ns))
        if kind == "StatefulSet":
            return self._dict(client.AppsV1Api(self.target_api).read_namespaced_stateful_set(name, ns))
        if kind == "CronJob":
            return self._dict(client.BatchV1Api(self.target_api).read_namespaced_cron_job(name, ns))
        raise ValueError(f"kube-power does not read {kind} workloads")

    def patch_workload(self, kind: str, ns: str, name: str, patch: dict) -> None:
        """Replicas through the /scale subresource, then the metadata; CronJobs in one patch."""
        if kind == "CronJob":
            client.BatchV1Api(self.target_api).patch_namespaced_cron_job(name, ns, patch, _content_type=MERGE_PATCH)
            return
        if kind not in ("Deployment", "StatefulSet"):
            raise ValueError(f"kube-power does not change {kind} workloads")
        apps = client.AppsV1Api(self.target_api)
        suffix = "deployment" if kind == "Deployment" else "stateful_set"
        if "replicas" in (patch.get("spec") or {}):
            scale = getattr(apps, f"patch_namespaced_{suffix}_scale")
            scale(name, ns, {"spec": {"replicas": patch["spec"]["replicas"]}}, _content_type=MERGE_PATCH)
        if "metadata" in patch:
            getattr(apps, f"patch_namespaced_{suffix}")(name, ns, {"metadata": patch["metadata"]}, _content_type=MERGE_PATCH)

    def list_pods(self, ns: str, selector: str = "") -> list[dict]:
        pods = client.CoreV1Api(self.target_api).list_namespaced_pod(ns, label_selector=selector).items
        return [self._dict(p) for p in pods]

    def create_event(self, involved: dict, reason: str, message: str) -> None:
        meta = involved.get("metadata") or {}
        now = datetime.now(UTC)
        event = client.EventsV1Event(
            metadata=client.V1ObjectMeta(generate_name=f"{meta.get('name', 'app')}.", namespace=meta.get("namespace")),
            event_time=now,
            action=reason,
            reason=reason,
            note=message[:1024],
            type="Normal" if reason in ("Stopped", "Started") else "Warning",
            reporting_controller=REPORTER,
            reporting_instance="kube-power",
            regarding=client.V1ObjectReference(
                api_version=involved.get("apiVersion"),
                kind=involved.get("kind"),
                name=meta.get("name"),
                namespace=meta.get("namespace"),
                uid=meta.get("uid"),
            ),
        )
        client.EventsV1Api(self.app_api).create_namespaced_event(meta.get("namespace") or self.app_namespace, event)
