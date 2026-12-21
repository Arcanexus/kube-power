"""The manifests of deploy/: the remote ClusterRole never deletes nor creates workloads."""

from pathlib import Path

import yaml

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def _docs(name):
    return [d for d in yaml.safe_load_all((DEPLOY / name).read_text()) if d]


def test_remote_rbac_has_no_delete_or_create_on_workloads():
    (role,) = [d for d in _docs("remote-cluster-rbac.yaml") if d["kind"] == "ClusterRole"]
    for rule in role["rules"]:
        assert "delete" not in rule["verbs"] and "deletecollection" not in rule["verbs"]
        if "create" in rule["verbs"]:
            assert rule["resources"] == ["events"]
        assert "secrets" not in rule["resources"] and "persistentvolumeclaims" not in rule["resources"]


def test_cluster_secret_example_parses():
    from kube_power.clusters import cluster_from_secret

    (doc,) = _docs("cluster-secret.example.yaml")
    import base64

    from kubernetes import client

    data = dict(doc["stringData"])
    data["config"] = data["config"].replace("<base64 ca.crt>", "").replace('"caData": "",', "")
    secret = client.V1Secret(
        metadata=client.V1ObjectMeta(name=doc["metadata"]["name"]),
        data={k: base64.b64encode(v.encode()).decode() for k, v in data.items()},
    )
    cluster = cluster_from_secret(secret, "secret")
    assert cluster.name == "lab" and cluster.server == "https://lab.example.com:6443"
