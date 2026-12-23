import datetime as dt
from pathlib import Path

import pytest
import yaml

from kube_power.config import (
    API_KEY_FORMAT,
    PERMISSIONS,
    ArgocdSettings,
    AuthSettings,
    check_api_key,
    check_auth,
    load_settings,
    parse_duration,
)

DATA = Path(__file__).parent / "data"


def _write(tmp_path, data) -> str:
    path = tmp_path / "config.yaml"
    path.write_text(data if isinstance(data, str) else yaml.safe_dump(data))
    return str(path)


def test_parse_duration():
    assert parse_duration("90") == 90
    assert parse_duration("5m") == 300
    assert parse_duration("6h") == 21600
    assert parse_duration("1d") == 86400
    assert parse_duration(30) == 30
    with pytest.raises(ValueError):
        parse_duration("abc")


def test_defaults(tmp_path):
    settings = load_settings(str(tmp_path / "missing.yaml"))
    assert settings.protected == ["argocd", "kube-power"]
    assert settings.timeouts.stop == 300 and settings.timeouts.start == 600
    assert settings.history_size == 100
    assert settings.operators == {}
    assert settings.clusters.in_cluster is True and settings.clusters.in_cluster_name == "in-cluster"
    assert settings.clusters.argocd == ArgocdSettings(namespace="argocd", url="", cluster="")
    assert settings.clusters.secret_label_selector == "power.arcanexus.com/secret-type=cluster"
    assert settings.auth.secret_name == "kube-power-auth"
    assert settings.auth.oidc.client_id_env == "KUBE_POWER_OIDC_CLIENT_ID"


def test_default_path_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBE_POWER_CONFIG", _write(tmp_path, {"historySize": 7}))
    assert load_settings().history_size == 7


def test_same_keys_as_kube_tower(tmp_path):
    example = yaml.safe_load((DATA / "kube-tower-example.yaml").read_text())
    kube_tower_only = {"auth": ["summaryPublic"]}
    for section, keys in kube_tower_only.items():
        for key in keys:
            with pytest.raises(ValueError, match=key):
                load_settings(_write(tmp_path, {section: {key: example[section][key]}}))
            del example[section][key]
    settings = load_settings(_write(tmp_path, example))
    assert settings.clusters.argocd_namespace == "argocd" and settings.clusters.request_timeout == 30
    assert settings.clusters.node_pool_labels[0] == "eks.amazonaws.com/nodegroup"
    assert settings.auth.session_duration == 24 * 3600 and settings.auth.oidc.default_role == "readonly"


def test_full_file(monkeypatch):
    monkeypatch.setenv("HOMEPAGE_KEY", "x")
    settings = load_settings(str(DATA / "config-full.yaml"))
    recipe = settings.operators["ascender"]
    assert recipe.namespaces == ["ascender"]
    assert recipe.block_if_pods == "ansible-awx-job-id"
    assert recipe.operator_selector == "control-plane=controller-manager" and recipe.operator_kind == "Deployment"
    assert settings.timeouts.stop == 300 and settings.timeouts.start == 900
    assert settings.history_size == 50
    assert settings.protected == ["argocd", "kube-power", "authentik", "traefik"]
    assert settings.logs.level == "DEBUG"
    assert settings.clusters.in_cluster_name == "k3s"
    assert settings.clusters.argocd.url == "https://argocd.example.com"
    assert settings.clusters.prometheus.url == "http://prometheus-operated.monitoring:9090"
    lab = settings.clusters.for_cluster("lab")
    assert lab.argocd.cluster == "k3s" and lab.prometheus.url == ""
    k3s = settings.clusters.for_cluster("k3s")
    assert k3s.argocd.cluster == "" and k3s.prometheus.url.startswith("http://prometheus")
    assert settings.auth.roles["lab-operators"].clusters == ["lab"]
    assert settings.auth.api_keys[0].expires_at() == dt.datetime(2027, 7, 1, tzinfo=dt.UTC)


def test_protected_not_duplicated(tmp_path):
    settings = load_settings(_write(tmp_path, {"protected": ["argocd", "dex"]}))
    assert settings.protected == ["argocd", "kube-power", "dex"]


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(ValueError, match="'typo'"):
        load_settings(_write(tmp_path, {"timeouts": {"typo": 1}}))


@pytest.mark.parametrize("section", ["images", "helm", "trivy", "registries", "git", "internal", "redis", "resources"])
def test_kube_tower_sections_rejected(tmp_path, section):
    with pytest.raises(ValueError, match=section):
        load_settings(_write(tmp_path, {section: {}}))


def test_operator_needs_namespaces(tmp_path):
    with pytest.raises(ValueError, match="operators.awx.namespaces"):
        load_settings(_write(tmp_path, {"operators": {"awx": {"operatorNamespace": "awx"}}}))


def test_operator_kind_checked(tmp_path):
    with pytest.raises(ValueError, match="operatorKind 'DaemonSet'"):
        load_settings(_write(tmp_path, {"operators": {"awx": {"namespaces": ["awx"], "operatorKind": "DaemonSet"}}}))


def test_operator_namespace_defaults_to_first_namespace(tmp_path):
    settings = load_settings(_write(tmp_path, {"operators": {"awx": {"namespaces": ["awx", "awx-db"]}}}))
    assert settings.operators["awx"].operator_namespace == "awx"


def test_timeouts_positive(tmp_path):
    with pytest.raises(ValueError, match="timeouts.stop"):
        load_settings(_write(tmp_path, {"timeouts": {"stop": 0}}))
    with pytest.raises(ValueError, match="historySize"):
        load_settings(_write(tmp_path, {"historySize": 0}))


def test_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBE_POWER_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("KUBE_POWER_OIDC_CLIENT_ID", " kube-power ")
    settings = load_settings(_write(tmp_path, {}))
    assert settings.logs.level == "WARNING" and settings.auth.oidc.client_id == "kube-power"


def test_permissions():
    assert PERMISSIONS == ("power", "profiles", "logs", "settings")
    auth = AuthSettings()
    assert auth.permissions(["readonly"]) == frozenset()
    assert auth.permissions(["admin"]) == frozenset(PERMISSIONS)
    assert auth.clusters(["admin"]) is None


def test_unknown_permission_rejected(tmp_path):
    with pytest.raises(ValueError, match="'scan'"):
        load_settings(_write(tmp_path, {"auth": {"roles": {"ops": {"permissions": ["scan"]}}}}))


def test_star_permission(tmp_path):
    settings = load_settings(_write(tmp_path, {"auth": {"roles": {"ops": {"permissions": ["*"], "clusters": ["lab-*"]}}}}))
    assert settings.auth.permissions(["ops"]) == frozenset(PERMISSIONS)
    assert settings.auth.clusters(["ops"]) == ("lab-*",)


def test_api_key_prefix():
    assert API_KEY_FORMAT.fullmatch("kp_" + "a" * 32)
    assert not API_KEY_FORMAT.fullmatch("kt_" + "a" * 32)
    assert not API_KEY_FORMAT.fullmatch("kp_" + "a" * 31)
    assert check_api_key("kp_" + "a" * 32) == ""
    assert "kp_" in check_api_key("kt_" + "a" * 32)


@pytest.mark.parametrize(
    "auth,message",
    [
        ({"roles": {"admin": {}}}, "built-in"),
        ({"users": [{"name": "bob", "role": "boss"}]}, "role must be one of"),
        ({"anonymousRole": "admin"}, "anonymousRole"),
        ({"users": [{"name": "admin"}]}, "each name once"),
        ({"apiKeys": [{"name": "k", "role": "boss", "keyEnv": "K"}]}, "role must be one of"),
        ({"apiKeys": [{"name": "k", "keyEnv": "K"}, {"name": "k", "keyEnv": "K"}]}, "each name once"),
        ({"apiKeys": [{"name": "k"}]}, "keyFile or keyEnv"),
        ({"apiKeys": [{"name": "k", "keyEnv": "K", "expires": "soon"}]}, "not a date"),
        ({"oidc": {"issuer": "https://idp"}}, "clientId is required"),
        ({"oidc": {"issuer": "https://idp", "clientId": "c"}}, "auth.url is required"),
        ({"url": "https://p/", "oidc": {"issuer": "https://idp", "clientId": "c", "defaultRole": "boss"}}, "defaultRole"),
        ({"url": "https://p/", "oidc": {"issuer": "https://idp", "clientId": "c", "roleGroups": {"boss": ["g"]}}}, "roleGroups"),
        ({"dexUrl": "http://dex:5556"}, "dexUrl"),
        ({"enabled": True, "admin": False}, "no account"),
    ],
)
def test_check_auth(tmp_path, auth, message):
    with pytest.raises(ValueError, match=message):
        load_settings(_write(tmp_path, {"auth": auth}))


def test_api_key_expiry_formats():
    from kube_power.config import ApiKey

    assert ApiKey("k").expires_at() is None
    assert ApiKey("k", expires="2027-06-30T12:00:00Z").expires_at() == dt.datetime(2027, 6, 30, 12, tzinfo=dt.UTC)
    assert ApiKey("k", expires="2027-06-30T12:00:00").expires_at().tzinfo == dt.UTC
    assert ApiKey("k", expires=dt.date(2027, 6, 30)).expires_at() == dt.datetime(2027, 7, 1, tzinfo=dt.UTC)
    assert ApiKey("k", expires=dt.datetime(2027, 6, 30, tzinfo=dt.UTC)).expires_at().day == 30


def test_check_auth_ok():
    check_auth(AuthSettings(enabled=True))


def test_argocd_namespaces_are_protected(tmp_path):
    data = {"clusters": {"argocd": {"namespace": "gitops"}, "overrides": {"lab": {"argocd": {"namespace": "argo"}}}}}
    settings = load_settings(_write(tmp_path, data))
    assert settings.protected_namespaces == ["gitops", "argo"]
    data = {"protectedNamespaces": ["vault"]}
    assert load_settings(_write(tmp_path, data)).protected_namespaces == ["argocd", "vault"]


@pytest.mark.parametrize("key", ["blockIfPods", "operatorSelector"])
def test_operator_selectors_checked(tmp_path, key):
    with pytest.raises(ValueError, match=f"operators.awx.{key}.*label selector"):
        load_settings(_write(tmp_path, {"operators": {"awx": {"namespaces": ["awx"], key: "job>1"}}}))
    settings = load_settings(_write(tmp_path, {"operators": {"awx": {"namespaces": ["awx"], key: "job in (a, b),!x"}}}))
    assert "awx" in settings.operators


def test_trusted_proxies(tmp_path):
    assert "10.0.0.0/8" in load_settings(_write(tmp_path, {})).trusted_proxies
    given = ["10.42.0.0/16", "fd00::1", "*"]
    assert load_settings(_write(tmp_path, {"trustedProxies": given})).trusted_proxies == given
    assert load_settings(_write(tmp_path, {"trustedProxies": []})).trusted_proxies == []


@pytest.mark.parametrize("value", [["traefik"], ["10.42.0.1/16"], "10.42.0.0/16", [10]])
def test_trusted_proxies_checked(tmp_path, value):
    with pytest.raises(ValueError, match="trustedProxies"):
        load_settings(_write(tmp_path, {"trustedProxies": value}))


def test_loses_data(tmp_path):
    assert load_settings(_write(tmp_path, {})).loses_data == []
    assert load_settings(_write(tmp_path, {"losesData": ["speedtest-*"]})).loses_data == ["speedtest-*"]
    for value in ("speedtest-tracker", [1], [""]):
        with pytest.raises(ValueError, match="losesData"):
            load_settings(_write(tmp_path, {"losesData": value}))
