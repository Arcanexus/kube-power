"""What kube-power knows about an app: its kind, its state and its workloads."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class AppKind(StrEnum):
    SIMPLE = "simple"  # its Deployments and StatefulSets to 0, its CronJobs suspended
    OPERATOR = "operator"  # an operator recipe of the config
    PROTECTED = "protected"  # listed in the config (and argocd, kube-power): no switch
    UNSTOPPABLE = "unstoppable"  # a DaemonSet or an HPA in the app: no switch, reason shown


class AppState(StrEnum):
    ON = "on"
    STOPPING = "stopping"
    OFF = "off"
    STARTING = "starting"
    ERROR = "error"
    # stopping or starting in the annotations, but no action runs for it in this process (kube-power
    # restarted in the middle): Retry replays the action.
    INTERRUPTED = "interrupted"


# Kinds whose replicas kube-power sets, and the kind it suspends.
SCALED_KINDS = ("Deployment", "StatefulSet")
SUSPENDED_KIND = "CronJob"


@dataclass(frozen=True)
class Workload:
    kind: str
    namespace: str
    name: str
    replicas: int | None  # Deployment, StatefulSet
    suspend: bool | None  # CronJob
    annotations: dict[str, str]
    ready: int = 0
    labels: dict[str, str] = field(default_factory=dict)
    # In the Application's status.resources (False: found in an operator recipe's namespaces only, e.g. what
    # the operator created).
    in_app: bool = True
    # spec.selector.matchLabels of a Deployment or StatefulSet: finds its pods.
    selector: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.namespace, self.name)


@dataclass
class App:
    cluster: str
    name: str
    namespace: str  # of the Application object
    kind: AppKind
    state: AppState
    reason: str
    workloads: list[Workload]
    by: str = ""
    at: str = ""
    error: str = ""
    category: str = ""
    ingress_url: str = ""
    pending_commits: int = 0

    @property
    def switchable(self) -> bool:
        return self.kind in (AppKind.SIMPLE, AppKind.OPERATOR)
