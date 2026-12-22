import pytest

from kube_power import annotations as ann
from kube_power.inventory import workload_from
from kube_power.model import App, AppKind, AppState
from kube_power.placement import free_nodes, place, pods_to_start

GI = 1024**3
REQUIRED = "requiredDuringSchedulingIgnoredDuringExecution"


def _node(name, cpu="4", memory="8Gi", pods="110", labels=None, **spec):
    labels = {"kubernetes.io/hostname": name, **(labels or {})}
    allocatable = {"cpu": cpu, "memory": memory, "pods": pods}
    return {"metadata": {"name": name, "labels": labels}, "spec": spec, "status": {"allocatable": allocatable}}


def _pod(cpu="100m", memory="1Gi", limit=None, node=None, labels=None, namespace="ns", **spec):
    resources = {"requests": {"cpu": cpu, "memory": memory}} | ({"limits": {"memory": limit, "cpu": "1"}} if limit else {})
    spec |= {"containers": [{"resources": resources}]} | ({"nodeName": node} if node else {})
    return {"metadata": {"namespace": namespace, "labels": labels or {}}, "spec": spec, "status": {"phase": "Running"}}


def _place(pods, nodes, running=()):
    return place(pods, free_nodes(nodes, running))


def _refused(pod, node, running=()):
    fit = _place([pod], [node], running).nodes["n1"]
    return fit.count, fit.reason, fit.detail


def _node_affinity(*terms):
    return {"nodeAffinity": {REQUIRED: {"nodeSelectorTerms": [{"matchExpressions": list(t)} for t in terms]}}}


def _between(kind, key="kubernetes.io/hostname", app="web", **term):
    return {kind: {REQUIRED: [{"topologyKey": key, "labelSelector": {"matchLabels": {"app": app}}} | term]}}


def test_room_is_what_the_pods_leave():
    running = [_pod("3", "6Gi", node="n1"), _pod("1", "1Gi", node="gone")]
    done = _pod("4", "8Gi", node="n1") | {"status": {"phase": "Succeeded"}}
    fit = _place([_pod("2", "3Gi")], [_node("n1")], [*running, done]).nodes["n1"]
    assert (fit.count, fit.reason, fit.cpu_lacks, fit.mem_lacks) == (0, "lacks", 1, GI)
    assert _refused(_pod("1", "2Gi"), _node("n1"), running) == (1, "", "")
    assert _refused(_pod(), _node("n1", pods="2"), running * 2)[1] == "slots"


def test_pods_may_go_to_different_nodes():
    pods = [_pod(memory="3Gi", limit="4Gi"), _pod(memory="6Gi", limit="6Gi"), _pod(memory="3Gi", limit="4Gi")]
    found = _place(pods, [_node("n1"), _node("n2")])
    assert (found.total, found.placed, found.mem, found.mem_limit, found.cpu_limit) == (3, 3, 12 * GI, 14 * GI, 3)
    assert (found.nodes["n1"].count, found.nodes["n1"].mem, found.nodes["n1"].mem_limit) == (1, 6 * GI, 6 * GI)
    assert _place(pods, [_node("n1")]).placed == 1
    assert _place([*pods, _pod()], [_node("n1")]).mem_limit is None  # a pod without a limit


def test_cordon_and_taints():
    assert _refused(_pod(), _node("n1", unschedulable=True)) == (0, "cordoned", "")
    dedicated = _node("n1", taints=[{"key": "dedicated", "value": "db", "effect": "NoSchedule"}])
    assert _refused(_pod(), dedicated) == (0, "taint", "dedicated=db")
    for toleration in (
        {"key": "dedicated", "value": "db", "effect": "NoSchedule"},
        {"key": "dedicated", "operator": "Exists"},
        {"operator": "Exists"},
    ):
        assert _refused(_pod(tolerations=[toleration]), dedicated)[0] == 1
    for toleration in ({"key": "dedicated", "value": "web"}, {"key": "dedicated", "operator": "Exists", "effect": "NoExecute"}):
        assert _refused(_pod(tolerations=[toleration]), dedicated)[0] == 0
    assert _refused(_pod(), _node("n1", taints=[{"key": "a", "effect": "PreferNoSchedule"}]))[0] == 1


def test_node_selector_and_name():
    node = _node("n1", labels={"disk": "ssd"})
    assert _refused(_pod(nodeSelector={"disk": "ssd"}), node)[0] == 1
    assert _refused(_pod(nodeSelector={"disk": "hdd"}), node) == (0, "selector", "disk=hdd")
    assert _refused(_pod(node="n2"), node) == (0, "selector", "n2")


@pytest.mark.parametrize(
    ("expression", "fits", "text"),
    [
        ({"key": "cores", "operator": "In", "values": ["8", "16"]}, True, "cores in (8, 16)"),
        ({"key": "kubernetes.io/hostname", "operator": "NotIn", "values": ["n1"]}, False, "kubernetes.io/hostname!=n1"),
        ({"key": "gpu", "operator": "Exists"}, False, "gpu"),
        ({"key": "gpu", "operator": "DoesNotExist"}, True, "!gpu"),
        ({"key": "cores", "operator": "Gt", "values": ["8"]}, False, "cores > 8"),
        ({"key": "cores", "operator": "Lt", "values": ["9"]}, True, "cores < 9"),
        ({"key": "gpu", "operator": "Lt", "values": ["9"]}, False, "gpu < 9"),
        ({"key": "cores", "operator": "Unknown"}, False, "cores"),
    ],
)
def test_node_affinity(expression, fits, text):
    found = _place([_pod(affinity=_node_affinity([expression]))], [_node("n1", labels={"cores": "8"})])
    assert found.rules == [text] and found.nodes["n1"].count == int(fits)
    assert (found.nodes["n1"].reason, found.nodes["n1"].detail) == (("", "") if fits else ("affinity", text))


def test_one_term_of_the_node_affinity_is_enough():
    ssd, arm = {"key": "disk", "operator": "In", "values": ["ssd"]}, {"key": "arch", "operator": "In", "values": ["arm64"]}
    node = _node("n1", labels={"disk": "ssd"})
    assert _refused(_pod(affinity=_node_affinity([arm], [ssd])), node)[0] == 1
    assert _refused(_pod(affinity=_node_affinity([arm, ssd])), node) == (0, "affinity", "arch=arm64, disk=ssd")
    assert _refused(_pod(affinity=_node_affinity([])), node)[0] == 0  # an empty term matches nothing
    fields = {"nodeAffinity": {REQUIRED: {"nodeSelectorTerms": [{"matchFields": [
        {"key": "metadata.name", "operator": "In", "values": ["n1"]}]}]}}}  # fmt: skip
    assert _refused(_pod(affinity=fields), node)[0] == 1
    preferred = {"nodeAffinity": {"preferredDuringSchedulingIgnoredDuringExecution": [{"weight": 1, "preference": {}}]}}
    assert _refused(_pod(affinity=preferred), node)[0] == 1


def test_pods_kept_apart():
    web = _pod(labels={"app": "web"}, affinity=_between("podAntiAffinity"))
    found = _place([web] * 3, [_node("n1"), _node("n2")])
    assert (found.placed, found.nodes["n1"].count, found.apart) == (2, 1, ["kubernetes.io/hostname"])
    zones = [_node("n1", labels={"zone": "a"}), _node("n2", labels={"zone": "a"})]
    assert _place([_pod(labels={"app": "web"}, affinity=_between("podAntiAffinity", "zone"))] * 2, zones).placed == 1
    # a pod already there keeps the new one away, from its own namespace only
    there = _pod(node="n1", affinity=_between("podAntiAffinity"))
    assert _refused(_pod(labels={"app": "web"}), _node("n1"), [there]) == (0, "pods", "")
    assert _refused(_pod(labels={"app": "web"}, namespace="other"), _node("n1"), [there])[0] == 1
    everywhere = _pod(node="n1", affinity=_between("podAntiAffinity", namespaceSelector={}))
    assert _refused(_pod(labels={"app": "web"}, namespace="other"), _node("n1"), [everywhere])[0] == 0


def test_pods_kept_together():
    near_db = _pod(labels={"app": "web"}, affinity=_between("podAffinity", app="db"))
    nodes = [_node("n1"), _node("n2")]
    found = _place([near_db], nodes, [_pod(node="n2", labels={"app": "db"})])
    assert (found.placed, found.together) == (1, ["kubernetes.io/hostname"])
    assert (found.nodes["n1"].reason, found.nodes["n2"].count) == ("pods", 1)
    assert _place([near_db], nodes).placed == 0
    group = _pod(labels={"app": "web"}, affinity=_between("podAffinity"))
    assert _place([group] * 2, nodes).placed == 2  # the first one goes anywhere


def test_pods_a_start_creates():
    def deployment(name, saved, spec):
        annotations = {} if saved is None else {ann.REPLICAS: saved}
        meta = {"name": name, "namespace": "ns", "annotations": annotations}
        template = {"metadata": {"labels": {"app": name}}, "spec": spec}
        return {"kind": "Deployment", "metadata": meta, "spec": {"replicas": 0, "template": template}}

    limited = {"containers": [{"resources": {"limits": {"memory": "2Gi", "cpu": "1"}, "requests": {"cpu": "100m"}}}]}
    web, idle = deployment("web", "2", limited), deployment("idle", None, limited)
    job = {"kind": "CronJob", "metadata": {"name": "job", "namespace": "ns"}, "spec": {"suspend": True}}
    objects = {"Deployment": {("ns", "web"): web, ("ns", "idle"): idle}, "CronJob": {("ns", "job"): job}}
    gone = deployment("gone", "1", {})
    app = App("k3s", "web", "argocd", AppKind.SIMPLE, AppState.OFF, "", [workload_from(o) for o in (web, idle, job, gone)])
    pods = pods_to_start(app, objects)
    assert len(pods) == 2 and pods[0]["metadata"] == {"namespace": "ns", "labels": {"app": "web"}}
    found = _place(pods, [_node("n1")])
    assert (found.mem, found.cpu, found.mem_limit) == (4 * GI, 0.2, 4 * GI)  # no memory request: its limit
