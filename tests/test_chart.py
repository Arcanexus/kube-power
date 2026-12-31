"""Helm chart rendering tests (adapted from kube-tower's): run where helm is installed (the CI helm job)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from kube_power.config import load_settings

ROOT = Path(__file__).parent.parent
HELM = os.environ.get("HELM_BIN") or shutil.which("helm")
CHART = ROOT / "charts" / "kube-power"
FULL = {
    "ingress": {"enabled": True},
    "metrics": {"serviceMonitor": {"enabled": True}},
    "networkPolicy": {"enabled": True, "prometheusNamespace": "observability"},
    "dex": {"enabled": True},
    "auth": {
        "url": "https://power.example.com",
        "users": [{"name": "alice", "role": "readonly", "existingSecret": "alice"}],
        "apiKeys": [{"name": "homepage", "existingSecret": "homepage", "expires": "2027-06-30"}],
        "roles": {"lab-ops": {"permissions": ["power"], "clusters": ["lab"]}},
    },
    "config": {
        "protected": ["authentik"],
        "operators": {"awx": {"namespaces": ["awx"], "blockIfPods": "ansible-awx-job-id"}},
        "schedules": {"rules": [{"name": "night", "action": "stop", "cron": "0 23 * * MON-FRI", "apps": ["immich"]}]},
    },
    "clusters": [
        {
            "name": "lab",
            "server": "https://lab:6443",
            "config": {"bearerToken": "t"},
            "argocd": {"url": "https://argocd.lab"},
            "prometheus": {"url": "http://prom.lab", "existingSecret": "lab-prom"},
        },
        {"existingSecret": "staging"},
    ],
}

needs_helm = pytest.mark.skipif(HELM is None, reason="helm is not installed")


def render(tmp_path, values: dict) -> dict[tuple[str, str], dict]:
    values_file = tmp_path / "values.yaml"
    values_file.write_text(yaml.safe_dump(values))
    out = subprocess.run(
        [HELM, "template", "kp", str(CHART), "-f", str(values_file)], check=True, capture_output=True, text=True
    ).stdout
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(out) if d}


def pod_spec(docs):
    return docs[("Deployment", "kp-kube-power")]["spec"]["template"]["spec"]


def test_no_kube_tower_reference():
    """kube-power never uses kube-tower: only attribution comments name it."""
    found = []
    files = [ROOT / "Dockerfile", *(ROOT / "src").rglob("*"), *(ROOT / "charts").rglob("*")]
    for path in files:
        if not path.is_file() or path.suffix in (".png", ".pyc"):
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"kube[-_]tower", line) and "adapted from kube-tower" not in line.lower():
                found.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    assert found == []


@needs_helm
def test_chart_has_no_volume_but_tmp(tmp_path):
    docs = render(tmp_path, FULL)
    volumes = pod_spec(docs)["volumes"]
    assert [v["name"] for v in volumes if "emptyDir" in v] == ["tmp"]
    assert [v["configMap"]["name"] for v in volumes if "configMap" in v] == ["kp-kube-power"]
    # nothing persistent: only the config, /tmp and the mounted Secrets (auth, passwords, keys, Prometheus)
    assert all(set(v) & {"emptyDir", "configMap", "secret"} for v in volumes)
    mounts = {m["name"]: m["mountPath"] for m in pod_spec(docs)["containers"][0]["volumeMounts"]}
    assert mounts["tmp"] == "/tmp"
    assert pod_spec(docs)["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    assert pod_spec(docs)["securityContext"]["runAsUser"] == 65532


@needs_helm
def test_chart_has_no_delete_verb(tmp_path):
    docs = render(tmp_path, {**FULL, "config": {**FULL["config"], "clusters": {"listSecrets": True, "useArgocdSecrets": True}}})
    roles = [d for (kind, _), d in docs.items() if kind in ("ClusterRole", "Role")]
    assert roles
    for role in roles:
        for rule in role["rules"]:
            assert "delete" not in rule["verbs"] and "deletecollection" not in rule["verbs"], rule
            if set(rule.get("apiGroups", [])) & {"apps", "batch", "argoproj.io", "autoscaling"}:
                assert "create" not in rule["verbs"], rule
    cluster_role = docs[("ClusterRole", "kp-kube-power")]["rules"]
    verbs = {(g, r): tuple(rule["verbs"]) for rule in cluster_role for g in rule["apiGroups"] for r in rule["resources"]}
    assert verbs[("argoproj.io", "applications")] == ("get", "list", "watch", "patch")
    assert verbs[("apps", "deployments/scale")] == ("get", "list", "watch", "patch")
    assert verbs[("batch", "cronjobs")] == ("get", "list", "watch", "patch")
    assert verbs[("apps", "daemonsets")] == ("get", "list", "watch")
    assert verbs[("metrics.k8s.io", "pods")] == ("get", "list")
    assert verbs[("events.k8s.io", "events")] == ("create",)
    role = docs[("Role", "kp-kube-power")]["rules"]
    assert {
        "resources": ["configmaps"],
        "resourceNames": ["kube-power-history"],
        "verbs": ["get", "update"],
        "apiGroups": [""],
    } in role
    secrets = next(r for r in role if r.get("resourceNames") and r["resources"] == ["secrets"])
    assert secrets["resourceNames"] == ["kp-kube-power-cluster-lab", "staging", "kp-kube-power-auth"]


@needs_helm
def test_chart_networkpolicy_ports(tmp_path):
    docs = render(tmp_path, FULL)
    rules = docs[("NetworkPolicy", "kp-kube-power")]["spec"]["ingress"]
    allowed = {
        r["ports"][0]["port"]: r["from"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] for r in rules
    }
    assert allowed == {"http": "kube-system", "metrics": "observability"}
    ingress = docs[("Ingress", "kp-kube-power")]["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
    assert ingress == {"name": "kp-kube-power", "port": {"name": "http"}}  # never the metrics port
    monitor = docs[("ServiceMonitor", "kp-kube-power")]["spec"]
    assert monitor["endpoints"][0]["port"] == "metrics"
    assert docs[("Service", "kp-kube-power-metrics")]["spec"]["ports"][0]["port"] == 9090


@needs_helm
def test_chart_config_roundtrip(tmp_path):
    docs = render(tmp_path, FULL)
    path = tmp_path / "config.yaml"
    path.write_text(docs[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    settings = load_settings(str(path))
    assert settings.protected[:3] == ["argocd", "kube-power", "authentik"]
    assert settings.operators["awx"].block_if_pods == "ansible-awx-job-id"
    assert settings.timeouts.stop == 300 and settings.timeouts.start == 600
    assert settings.schedules.timezone == "Europe/Paris" and settings.schedules.rules[0].cron == "0 23 * * MON-FRI"
    assert settings.clusters.secret_names == ["kp-kube-power-cluster-lab", "staging"]
    lab = settings.clusters.for_cluster("lab")
    assert lab.argocd.url == "https://argocd.lab" and lab.argocd.namespace == "argocd"
    assert lab.prometheus.auth_header_file == "/etc/kube-power/prometheus/0/authorization"
    assert settings.auth.enabled and settings.auth.dex_url == "http://kp-kube-power-dex:5556"
    assert settings.auth.roles["lab-ops"].clusters == ["lab"]
    assert settings.auth.api_keys[0].key_file == "/etc/kube-power/api-keys/0/apiKey"
    # defaults render too
    docs = render(tmp_path, {})
    path.write_text(docs[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    assert load_settings(str(path)).auth.enabled and not load_settings(str(path)).mcp.enabled
    docs = render(tmp_path, {"config": {"mcp": {"enabled": True}}})
    path.write_text(docs[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    assert load_settings(str(path)).mcp.enabled and not load_settings(str(path)).mcp.oauth.enabled
    oauth = {"enabled": True, "clientId": "kube-power-mcp", "issuer": "https://idp/mcp/", "power": True}
    oidc = {"issuer": "https://idp/ui/", "clientId": "kube-power"}
    values = {"config": {"mcp": {"enabled": True, "oauth": oauth}}, "auth": {"url": "https://kp/", "oidc": oidc}}
    path.write_text(render(tmp_path, values)[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    found = load_settings(str(path)).mcp.oauth
    assert (found.client_id, found.issuer, found.power) == ("kube-power-mcp", "https://idp/mcp/", True)
    resources = pod_spec(docs)["containers"][0]["resources"]
    assert resources == {"requests": {"cpu": "50m", "memory": "96Mi"}, "limits": {"memory": "256Mi"}}


TARGETS = [
    {
        "name": "phone",
        "type": "ntfy",
        "url": "https://ntfy.sh",
        "topic": "kp",
        "existingSecret": "ntfy",
        "tokenKey": "t",
        "priorities": {"skipped": 2},
    },
    {"name": "chat", "type": "discord", "existingSecret": "discord"},
    {"name": "family", "type": "telegram", "chatId": -1001234567890, "existingSecret": "telegram"},
    {"name": "auto", "type": "webhook", "url": "https://n8n.example.com/hook"},
]


@needs_helm
def test_chart_notifications(tmp_path):
    docs = render(tmp_path, {**FULL, "notifications": {"language": "fr", "targets": TARGETS}})
    path = tmp_path / "config.yaml"
    path.write_text(docs[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    settings = load_settings(str(path)).notifications
    phone, chat, family, auto = settings.targets
    assert settings.language == "fr" and phone.token_file == "/etc/kube-power/notifications/0/t" and phone.topic == "kp"
    assert chat.url_file == "/etc/kube-power/notifications/1/url" and family.token_file.endswith("/2/token")
    assert family.chat_id == "-1001234567890" and (auto.url, auto.url_file) == ("https://n8n.example.com/hook", "")
    spec = pod_spec(docs)
    volumes = {v["name"]: v["secret"] for v in spec["volumes"] if v["name"].startswith("notification-")}
    assert volumes == {
        f"notification-{i}": {"secretName": n, "optional": True} for i, n in enumerate(("ntfy", "discord", "telegram"))
    }
    mounts = [m["mountPath"] for m in spec["containers"][0]["volumeMounts"] if m["name"].startswith("notification-")]
    assert mounts == [f"/etc/kube-power/notifications/{i}" for i in range(3)]


@needs_helm
def test_chart_notifications_of_old_values_and_a_numeric_topic(tmp_path):
    render(tmp_path, {"notifications": None})  # helm upgrade --reuse-values from 1.0.x has no such key
    docs = render(tmp_path, {"notifications": {"targets": [{**TARGETS[0], "topic": 1234567}]}})
    config = yaml.safe_load(docs[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    assert config["notifications"]["targets"][0]["topic"] == "1234567"


@needs_helm
@pytest.mark.parametrize(
    "target",
    [
        {"name": "chat", "type": "discord", "url": "https://discord.com/api/webhooks/1/x", "existingSecret": "d"},
        {"name": "chat", "type": "discord"},
        {"name": "phone", "type": "ntfy", "url": "https://ntfy.sh", "topic": "kp", "token": "x"},
        {"name": "phone", "type": "ntfy", "url": "https://ntfy.sh", "topic": "kp", "existingSecret": "ntfy"},
    ],
)
def test_chart_refuses_a_secret_in_the_values(tmp_path, target):
    with pytest.raises(subprocess.CalledProcessError):
        render(tmp_path, {"notifications": {"targets": [target]}})


NTFY = {
    "enabled": True,
    "url": "https://ntfy.example.com",
    "existingSecret": "kp-ntfy",
    "ingress": {"enabled": True, "className": "traefik", "annotations": {"a": "b"}, "tls": [{"secretName": "t"}]},
    "config": {"auth-access": ["kube-power:kube-power:wo", "alex:kube-power:ro"]},
}


@needs_helm
def test_chart_has_no_ntfy_by_default(tmp_path):
    docs = render(tmp_path, {})
    assert not [name for _, name in docs if "ntfy" in name]
    render(tmp_path, {"ntfy": None})  # helm upgrade --reuse-values from 1.0.x has no such key


@needs_helm
def test_chart_ntfy_server(tmp_path):
    docs = render(tmp_path, {**FULL, "ntfy": NTFY})
    config = yaml.safe_load(docs[("ConfigMap", "kp-kube-power-ntfy")]["data"]["server.yml"])
    assert config["base-url"] == "https://ntfy.example.com" and config["behind-proxy"] is True
    assert config["cache-duration"] == "12h"
    assert config["auth-default-access"] == "deny-all" and config["auth-access"] == NTFY["config"]["auth-access"]
    deployment = docs[("Deployment", "kp-kube-power-ntfy")]["spec"]
    assert (deployment["replicas"], deployment["strategy"]) == (1, {"type": "Recreate"})
    spec = deployment["template"]["spec"]
    container = spec["containers"][0]
    assert spec["automountServiceAccountToken"] is False and spec["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    env = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in container["env"]}
    assert env == {
        "NTFY_AUTH_USERS": {"name": "kp-ntfy", "key": "users"},
        "NTFY_AUTH_TOKENS": {"name": "kp-ntfy", "key": "tokens"},
    }
    assert {"name": "data", "emptyDir": {}} in spec["volumes"]
    # its Service selects its pods only, and kube-power's does not select them
    service = docs[("Service", "kp-kube-power-ntfy")]["spec"]
    assert service["selector"] == deployment["template"]["metadata"]["labels"]
    assert docs[("Service", "kp-kube-power")]["spec"]["selector"].items() - service["selector"].items()
    rule = docs[("Ingress", "kp-kube-power-ntfy")]["spec"]
    assert rule["rules"][0]["host"] == "ntfy.example.com" and rule["ingressClassName"] == "traefik"
    egress = docs[("NetworkPolicy", "kp-kube-power")]["spec"]["egress"]
    to_ntfy = [r for r in egress if r.get("to") == [{"podSelector": {"matchLabels": service["selector"]}}]]
    assert to_ntfy[0]["ports"] == [{"port": 8080, "protocol": "TCP"}]


@needs_helm
def test_chart_ntfy_is_a_target_of_the_notifications(tmp_path):
    ntfy = {**NTFY, "priorities": {"start": 4, "test": 1}}
    docs = render(tmp_path, {**FULL, "ntfy": ntfy, "notifications": {"language": "fr", "targets": TARGETS}})
    path = tmp_path / "config.yaml"
    path.write_text(docs[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    settings = load_settings(str(path)).notifications
    target = settings.targets[-1]
    assert len(settings.targets) == 5 and settings.language == "fr"
    assert settings.targets[2].chat_id == "-1001234567890"
    assert (target.name, target.type, target.url) == ("ntfy", "ntfy", "http://kp-kube-power-ntfy")
    assert (settings.targets[0].priorities, target.priorities) == ({"skipped": 2}, {"start": 4, "test": 1})
    assert (target.topic, target.token_file) == ("kube-power", "/etc/kube-power/notifications/4/token")
    volumes = {v["name"]: v.get("secret") for v in pod_spec(docs)["volumes"]}
    assert volumes["notification-4"] == {"secretName": "kp-ntfy", "optional": True}


@needs_helm
@pytest.mark.parametrize("retention, duration", [("7d", "7d"), (0, "0"), ("0", "0")])
def test_chart_ntfy_retention(tmp_path, retention, duration):
    docs = render(tmp_path, {"ntfy": {**NTFY, "retention": retention}})
    config = yaml.safe_load(docs[("ConfigMap", "kp-kube-power-ntfy")]["data"]["server.yml"])
    assert config["cache-duration"] == duration


@needs_helm
def test_chart_ntfy_storage_and_open_access(tmp_path):
    values = {**NTFY, "existingClaim": "ntfy-data", "existingSecret": "", "config": {"auth-default-access": "read-write"}}
    docs = render(tmp_path, {"ntfy": values})
    spec = docs[("Deployment", "kp-kube-power-ntfy")]["spec"]["template"]["spec"]
    assert {"name": "data", "persistentVolumeClaim": {"claimName": "ntfy-data"}} in spec["volumes"]
    assert "env" not in spec["containers"][0]
    config = yaml.safe_load(docs[("ConfigMap", "kp-kube-power")]["data"]["config.yaml"])
    assert "tokenFile" not in config["notifications"]["targets"][0]
    assert not [k for k, _ in docs if k == "PersistentVolumeClaim"]


@needs_helm
@pytest.mark.parametrize(
    "change, message",
    [
        ({"url": ""}, "ntfy.url"),
        ({"url": "https://example.com/ntfy"}, "ntfy.url"),
        ({"url": "ntfy.example.com"}, "ntfy.url"),
        ({"existingSecret": ""}, "ntfy.existingSecret"),
        ({"config": {"auth-users": ["alex:hash:admin"]}}, "auth-users"),
        ({"config": {"auth-tokens": ["alex:tk_x"]}}, "auth-tokens"),
    ],
)
def test_chart_refuses_a_wrong_ntfy(tmp_path, change, message):
    with pytest.raises(subprocess.CalledProcessError) as error:
        render(tmp_path, {"ntfy": {**NTFY, **change}})
    assert message in error.value.stderr


def test_one_version_everywhere():
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    pyproject = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)[1]
    assert chart["version"] == chart["appVersion"] == pyproject
