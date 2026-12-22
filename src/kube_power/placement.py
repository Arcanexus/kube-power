"""Where the pods of an app that is off could go: a simplified Kubernetes scheduler (pure).

Followed: requests against what is left on the node, the number of pods of a node, cordoned nodes, taints and
tolerations, nodeSelector, required node affinity, required pod affinity and anti-affinity. Not followed: the preferred
rules (they never keep a pod away), topology spread, the volumes bound to a node, the ports of the host, priorities."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from kube_power import annotations as ann
from kube_power.model import SCALED_KINDS, App
from kube_power.resources import active, pod_resources, quantity

HOSTNAME = "kubernetes.io/hostname"
UNSCHEDULABLE = {"key": "node.kubernetes.io/unschedulable", "effect": "NoSchedule"}
MAX_PODS = 110  # the kubelet's default


@dataclass
class Node:
    name: str
    labels: dict[str, str]
    taints: list[dict]
    cpu: float  # not reserved
    mem: int
    slots: int  # pods it may still take
    pods: list[dict] = field(default_factory=list)


@dataclass
class NodeFit:
    """What one node could take of an app."""

    count: int = 0  # pods of the app that fit on this node alone
    cpu: float = 0.0  # their requests
    mem: int = 0
    mem_limit: int | None = 0  # their memory limit, None when one of them has none
    # Without room for any: cordoned, taint, selector, affinity, pods (a rule between pods), slots or lacks
    reason: str = ""
    detail: str = ""
    cpu_lacks: float = 0.0
    mem_lacks: int = 0


@dataclass
class Placement:
    total: int = 0  # pods to start
    placed: int = 0  # the ones that find a place, all nodes together
    cpu: float = 0.0  # requests of all of them
    mem: int = 0
    cpu_limit: float | None = None  # None: a pod has no limit
    mem_limit: int | None = None
    rules: list[str] = field(default_factory=list)  # nodeSelector and node affinity, as kubectl selectors
    apart: list[str] = field(default_factory=list)  # topology keys of the anti-affinities
    together: list[str] = field(default_factory=list)  # and of the affinities
    nodes: dict[str, NodeFit] = field(default_factory=dict)


# --- selectors --------------------------------------------------------------------------------------
def _matches(expression: dict, labels: dict[str, str]) -> bool:
    key, operator, values = expression.get("key", ""), expression.get("operator"), expression.get("values") or []
    value = labels.get(key)
    if operator == "In":
        return value in values
    if operator == "NotIn":
        return value not in values
    if operator == "Exists":
        return key in labels
    if operator == "DoesNotExist":
        return key not in labels
    if operator in ("Gt", "Lt"):
        try:
            return int(value) > int(values[0]) if operator == "Gt" else int(value) < int(values[0])
        except (TypeError, ValueError, IndexError):
            return False
    return False


def _text(expression: dict) -> str:
    """An expression as kubectl writes it."""
    key, operator, values = expression.get("key", ""), expression.get("operator"), expression.get("values") or []
    if operator in ("In", "NotIn"):
        if len(values) == 1:
            return f"{key}{'=' if operator == 'In' else '!='}{values[0]}"
        return f"{key} {operator.lower()} ({', '.join(values)})"
    if operator in ("Gt", "Lt"):
        return f"{key} {'>' if operator == 'Gt' else '<'} {values[0] if values else ''}"
    return f"!{key}" if operator == "DoesNotExist" else key


def _node_terms(spec: dict) -> list[dict] | None:
    """The terms of the required node affinity (one must match); None without any."""
    affinity = (spec.get("affinity") or {}).get("nodeAffinity") or {}
    required = affinity.get("requiredDuringSchedulingIgnoredDuringExecution")
    return None if required is None else required.get("nodeSelectorTerms") or []


def _term_matches(term: dict, node: Node) -> bool:
    expressions, fields = term.get("matchExpressions") or [], term.get("matchFields") or []
    if not expressions and not fields:
        return False  # an empty term matches no node
    names = {"metadata.name": node.name}
    return all(_matches(e, node.labels) for e in expressions) and all(_matches(f, names) for f in fields)


def _term_text(term: dict) -> str:
    return ", ".join(_text(e) for e in [*(term.get("matchExpressions") or []), *(term.get("matchFields") or [])])


def _tolerates(spec: dict, taint: dict) -> bool:
    for toleration in spec.get("tolerations") or []:
        if toleration.get("effect") and toleration["effect"] != taint.get("effect"):
            continue
        exists = toleration.get("operator") == "Exists"
        if not toleration.get("key"):
            if exists:
                return True
        elif toleration["key"] == taint.get("key"):
            if exists or (toleration.get("value") or "") == (taint.get("value") or ""):
                return True
    return False


# --- rules between pods -----------------------------------------------------------------------------
def _pod_terms(pod: dict, kind: str) -> list[dict]:
    affinity = ((pod.get("spec") or {}).get("affinity") or {}).get(kind) or {}
    # Terms choosing namespaces by their labels: kube-power does not read them, the rule is left out
    required = affinity.get("requiredDuringSchedulingIgnoredDuringExecution") or []
    return [t for t in required if not t.get("namespaceSelector")]


def _selects(term: dict, owner: dict, pod: dict) -> bool:
    """The term of `owner` selects `pod`."""
    meta, selector = pod.get("metadata") or {}, term.get("labelSelector")
    if selector is None:
        return False
    if term.get("namespaceSelector") is None:  # {} is every namespace
        if meta.get("namespace") not in (term.get("namespaces") or [(owner.get("metadata") or {}).get("namespace")]):
            return False
    labels = meta.get("labels") or {}
    return all(labels.get(k) == v for k, v in (selector.get("matchLabels") or {}).items()) and all(
        _matches(e, labels) for e in selector.get("matchExpressions") or []
    )


def _same_domain(a: Node, b: Node, key: str) -> bool:
    return a.name == b.name if key == HOSTNAME else key in a.labels and a.labels[key] == b.labels.get(key)


def _pods_allow(pod: dict, node: Node, nodes: list[Node]) -> bool:
    for term in _pod_terms(pod, "podAntiAffinity"):
        near = (n for n in nodes if _same_domain(node, n, term.get("topologyKey", "")))
        if any(_selects(term, pod, other) for n in near for other in n.pods):
            return False
    for n in nodes:  # and the pods already there that want to stay apart from it
        for other in n.pods:
            for term in _pod_terms(other, "podAntiAffinity"):
                if _same_domain(node, n, term.get("topologyKey", "")) and _selects(term, other, pod):
                    return False
    for term in _pod_terms(pod, "podAffinity"):
        found = [n for n in nodes if any(_selects(term, pod, other) for other in n.pods)]
        if not found and _selects(term, pod, pod):
            continue  # the first pod of a group that wants to stay together
        if not any(_same_domain(node, n, term.get("topologyKey", "")) for n in found):
            return False
    return True


# --- one pod, one node ------------------------------------------------------------------------------
def _refusal(pod: dict, node: Node, nodes: list[Node]) -> tuple[str, str]:
    """(reason, detail) why the node cannot take the pod, whatever its room; ("", "") when it can."""
    spec = pod["spec"]
    for taint in node.taints:
        if taint.get("effect") in ("NoSchedule", "NoExecute") and not _tolerates(spec, taint):
            if taint["key"] == UNSCHEDULABLE["key"]:
                return "cordoned", ""
            return "taint", taint["key"] + (f"={taint['value']}" if taint.get("value") else "")
    for key, value in (spec.get("nodeSelector") or {}).items():
        if node.labels.get(key) != value:
            return "selector", f"{key}={value}"
    if spec.get("nodeName") and spec["nodeName"] != node.name:
        return "selector", spec["nodeName"]
    terms = _node_terms(spec)
    if terms is not None and not any(_term_matches(t, node) for t in terms):
        return "affinity", " | ".join(_term_text(t) for t in terms)
    return ("", "") if _pods_allow(pod, node, nodes) else ("pods", "")


def _lacks(pod: dict, node: Node) -> tuple[float, int]:
    cpu, _, mem, _ = pod_resources(pod)
    return max(round(cpu - node.cpu, 6), 0.0), max(mem - node.mem, 0)


def _put(pod: dict, node: Node) -> None:
    cpu, _, mem, _ = pod_resources(pod)
    node.cpu, node.mem, node.slots = node.cpu - cpu, node.mem - mem, node.slots - 1
    node.pods.append(pod)


def _copy(nodes: list[Node]) -> list[Node]:
    return [Node(n.name, n.labels, n.taints, n.cpu, n.mem, n.slots, list(n.pods)) for n in nodes]


# --- the cluster and the app ------------------------------------------------------------------------
def free_nodes(nodes: Iterable[dict], pods: Iterable[dict]) -> list[Node]:
    """The nodes with what their pods leave."""
    found: dict[str, Node] = {}
    for node in nodes:
        meta, spec = node.get("metadata") or {}, node.get("spec") or {}
        allocatable = (node.get("status") or {}).get("allocatable") or {}
        taints = list(spec.get("taints") or [])
        if spec.get("unschedulable") and all(t.get("key") != UNSCHEDULABLE["key"] for t in taints):
            taints.append(UNSCHEDULABLE)
        # A cordoned node is said cordoned, not tainted
        taints.sort(key=lambda t: t.get("key") != UNSCHEDULABLE["key"])
        name = meta.get("name", "")
        found[name] = Node(
            name,
            meta.get("labels") or {},
            taints,
            quantity(allocatable.get("cpu")),
            int(quantity(allocatable.get("memory"))),
            int(quantity(allocatable.get("pods"))) or MAX_PODS,
        )
    for pod in filter(active, pods):
        node = found.get((pod.get("spec") or {}).get("nodeName"))
        if node is not None:
            _put(pod, node)
    return list(found.values())


def _with_default_requests(spec: dict) -> dict:
    """A container with a limit and no request reserves its limit."""

    def container(c: dict) -> dict:
        resources = c.get("resources") or {}
        requests = (resources.get("limits") or {}) | (resources.get("requests") or {})
        return c | {"resources": resources | {"requests": requests}}

    return spec | {k: [container(c) for c in spec[k]] for k in ("containers", "initContainers") if spec.get(k)}


def pods_to_start(app: App, objects: dict[str, dict[tuple[str, str], dict]]) -> list[dict]:
    """The pods a start creates, from the templates of the workloads and the replicas saved at the stop. The CronJobs
    start none."""
    pods = []
    for workload in app.workloads:
        obj = objects.get(workload.kind, {}).get((workload.namespace, workload.name))
        if workload.kind not in SCALED_KINDS or obj is None:
            continue
        saved = ann.saved_replicas(workload.annotations)
        template = (obj.get("spec") or {}).get("template") or {}
        labels = (template.get("metadata") or {}).get("labels") or {}
        pod = {
            "metadata": {"namespace": workload.namespace, "labels": labels},
            "spec": _with_default_requests(template.get("spec") or {}),
            "status": {"phase": "Pending"},
        }
        pods += [pod] * (saved if saved is not None else workload.replicas or 0)
    return pods


def place(pods: list[dict], nodes: list[Node]) -> Placement:
    """Biggest pod first, each on the node with the most memory left among the ones that take it."""
    pods = sorted(pods, key=lambda p: pod_resources(p)[2::-2], reverse=True)
    sizes = [pod_resources(p) for p in pods]

    def limit(index: int):
        return sum(s[index] for s in sizes) if sizes and all(s[index] for s in sizes) else None

    result = Placement(len(pods), 0, sum(s[0] for s in sizes), sum(s[2] for s in sizes), limit(1), limit(3))
    for pod in pods:
        spec = pod["spec"]
        rules = [f"{k}={v}" for k, v in (spec.get("nodeSelector") or {}).items()]
        if terms := _node_terms(spec):
            rules.append(" | ".join(_term_text(t) for t in terms))
        result.rules += [r for r in rules if r not in result.rules]
        for kind, keys in (("podAntiAffinity", result.apart), ("podAffinity", result.together)):
            keys += [k for t in _pod_terms(pod, kind) if (k := t.get("topologyKey", "")) not in keys]

    together = _copy(nodes)
    for pod in pods:
        able = [n for n in together if n.slots > 0 and not any(_lacks(pod, n)) and not _refusal(pod, n, together)[0]]
        if able:
            _put(pod, max(able, key=lambda n: n.mem))
            result.placed += 1

    for i, node in enumerate(nodes):
        alone = _copy(nodes)
        target, fit = alone[i], NodeFit()
        for pod, (cpu, _, mem, mem_limit) in zip(pods, sizes, strict=True):
            reason, detail = _refusal(pod, target, alone)
            lacks = _lacks(pod, target)
            if not reason and target.slots <= 0:
                reason = "slots"
            if not reason and any(lacks):
                reason = "lacks"
            if not reason:
                _put(pod, target)
                fit.count, fit.cpu, fit.mem = fit.count + 1, fit.cpu + cpu, fit.mem + mem
                fit.mem_limit = fit.mem_limit + mem_limit if mem_limit and fit.mem_limit is not None else None
            elif not fit.reason:
                fit.reason, fit.detail, (fit.cpu_lacks, fit.mem_lacks) = reason, detail, lacks
        result.nodes[node.name] = fit
    return result
