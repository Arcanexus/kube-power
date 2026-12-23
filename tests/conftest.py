"""FakeOps: the Kubernetes operations of kube-power in memory, every call recorded."""

from __future__ import annotations

import copy

import pytest


def merge(target: dict, patch: dict) -> dict:
    """JSON merge patch (RFC 7386): None removes a key."""
    for key, value in patch.items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict) and isinstance(target.get(key), dict):
            merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)
    return target


class Crash(BaseException):
    """kube-power killed in the middle of an action (not an Exception: the executor does not catch it)."""


class FakeOps:
    def __init__(self):
        self.applications: dict[str, dict] = {}
        self.workloads: dict[tuple[str, str, str], dict] = {}
        self.extra_pods: list[dict] = []
        self.events: list[tuple[dict, str, str]] = []
        self.calls: list[tuple] = []
        self.stuck_pods = False  # pods never go away
        self.healthy = True  # Applications report Synced and Healthy
        self.out_of_sync = False  # Applications report OutOfSync even when healthy (a webhook, a manual sync)
        self.ready = True  # workloads report all their replicas ready
        self.drops_pause = False  # Argo CD before 3.1: automated.enabled is not in its CRD
        self.crash_after_patches: int | None = None  # raise Crash after this many workload patches

    # --- fixtures ---------------------------------------------------------------------------------
    def add_application(self, name, automated=None, annotations=None, resources=None, namespace="argocd", **extra):
        sync_policy = (
            {} if automated is False else {"automated": automated if automated is not None else {"prune": True, "selfHeal": True}}
        )
        self.applications[name] = {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"name": name, "namespace": namespace, "annotations": dict(annotations or {}), "labels": {}},
            "spec": {"syncPolicy": sync_policy, "destination": {"server": "https://kubernetes.default.svc"}},
            "status": {"resources": resources or [], "sync": {"status": "Synced"}, "health": {"status": "Healthy"}},
            **extra,
        }
        return self.applications[name]

    def add_workload(self, kind, ns, name, replicas=None, suspend=None, annotations=None, labels=None):
        spec: dict = {"selector": {"matchLabels": {"app": name}}}
        if kind == "CronJob":
            spec = {"suspend": bool(suspend)}
        else:
            spec["replicas"] = 1 if replicas is None else replicas
        obj = {
            "kind": kind,
            "metadata": {"name": name, "namespace": ns, "annotations": dict(annotations or {}), "labels": dict(labels or {})},
            "spec": spec,
            "status": {},
        }
        self.workloads[(kind, ns, name)] = obj
        return obj

    # --- KubeOps ----------------------------------------------------------------------------------
    def get_application(self, name):
        self.calls.append(("get_application", name))
        app = copy.deepcopy(self.applications[name])
        app["status"]["sync"]["status"] = "Synced" if self.healthy and not self.out_of_sync else "OutOfSync"
        app["status"]["health"]["status"] = "Healthy" if self.healthy else "Progressing"
        return app

    def patch_application(self, name, patch):
        self.calls.append(("patch_application", name, copy.deepcopy(patch)))
        merge(self.applications[name], patch)
        if self.drops_pause:
            self.applications[name]["spec"]["syncPolicy"].get("automated", {}).pop("enabled", None)

    def get_workload(self, kind, ns, name):
        self.calls.append(("get_workload", kind, ns, name))
        obj = copy.deepcopy(self.workloads[(kind, ns, name)])
        if kind != "CronJob":
            obj["status"]["readyReplicas"] = obj["spec"]["replicas"] if self.ready else 0
        return obj

    def patch_workload(self, kind, ns, name, patch):
        self.calls.append(("patch_workload", kind, ns, name, copy.deepcopy(patch)))
        merge(self.workloads[(kind, ns, name)], patch)
        if self.crash_after_patches is not None:
            self.crash_after_patches -= 1
            if self.crash_after_patches <= 0:
                self.crash_after_patches = None
                raise Crash()

    def list_pods(self, ns, selector=""):
        self.calls.append(("list_pods", ns, selector))
        pods = []
        for (kind, wns, name), obj in self.workloads.items():
            if kind == "CronJob" or wns != ns:
                continue
            count = obj["spec"]["replicas"] or (1 if self.stuck_pods else 0)
            labels = obj["spec"]["selector"]["matchLabels"]
            pods += [
                {"metadata": {"name": f"{name}-{i}", "namespace": ns, "labels": labels}, "status": {"phase": "Running"}}
                for i in range(count)
            ]
        pods += [p for p in self.extra_pods if p["metadata"]["namespace"] == ns]
        wanted = dict(term.split("=", 1) for term in selector.split(",") if term)
        return [p for p in pods if all(p["metadata"]["labels"].get(k) == v for k, v in wanted.items())]

    def create_event(self, involved, reason, message):
        self.calls.append(("create_event", involved.get("metadata", {}).get("name"), reason, message))
        self.events.append((involved, reason, message))


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def ops():
    return FakeOps()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def secret_dir(tmp_path):
    """The auth Secret mounted: admin password s3cret."""
    (tmp_path / "admin.password").write_text("s3cret\n")
    (tmp_path / "session.key").write_text("k" * 40)
    return tmp_path
