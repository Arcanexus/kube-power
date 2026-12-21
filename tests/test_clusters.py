import base64
import json

import pytest
from kubernetes import client

from kube_power.clusters import ClusterRegistry, cluster_from_secret
from kube_power.config import ClustersSettings


def _secret(secret_name, **data):
    return client.V1Secret(
        metadata=client.V1ObjectMeta(name=secret_name),
        data={k: base64.b64encode(v.encode()).decode() for k, v in data.items()},
    )


def test_argocd_format_secret():
    cfg = {"bearerToken": "tok", "tlsClientConfig": {"insecure": True}}
    cluster = cluster_from_secret(_secret("s1", name="prod", server="https://prod:6443", config=json.dumps(cfg)), "secret")
    assert cluster.name == "prod" and cluster.server == "https://prod:6443"
    conf = cluster.api_client.configuration
    assert conf.api_key["authorization"] == "Bearer tok" and conf.verify_ssl is False


def test_kubeconfig_secret():
    kubeconfig = """
apiVersion: v1
kind: Config
clusters: [{name: c, cluster: {server: "https://k:6443", insecure-skip-tls-verify: true}}]
users: [{name: u, user: {token: abc}}]
contexts: [{name: ctx, context: {cluster: c, user: u}}]
current-context: ctx
"""
    cluster = cluster_from_secret(_secret("lab", kubeconfig=kubeconfig), "secret")
    assert cluster.name == "lab" and cluster.server == "https://k:6443"


def _kubeconfig(user: dict, cluster: dict | None = None) -> str:
    return json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Config",
            "clusters": [{"name": "c", "cluster": cluster or {"server": "https://k:6443", "insecure-skip-tls-verify": True}}],
            "users": [{"name": "u", "user": user}],
            "contexts": [{"name": "ctx", "context": {"cluster": "c", "user": "u"}}],
            "current-context": "ctx",
        }
    )


EXEC_USER = {
    "exec": {
        "apiVersion": "client.authentication.k8s.io/v1beta1",
        "command": "/opt/kube-power/bin/plugin",
        "args": ["get-token"],
    }
}


def test_kubeconfig_exec_refused_by_default(monkeypatch):
    ran = []
    monkeypatch.setattr("kubernetes.config.exec_provider.subprocess.Popen", lambda *a, **k: ran.append(a))
    with pytest.raises(ValueError, match="exec command '/opt/kube-power/bin/plugin' is not allowed.*clusters.execCommands"):
        cluster_from_secret(_secret("eks", kubeconfig=_kubeconfig(EXEC_USER)), "secret")
    with pytest.raises(ValueError, match="not allowed"):
        cluster_from_secret(_secret("eks", kubeconfig=_kubeconfig(EXEC_USER)), "secret", ["plugin"])  # not the same command
    assert ran == []


def test_kubeconfig_exec_allowed_command(monkeypatch):
    class Process:
        returncode = 0
        stdout = None

        def __init__(self, args, **kwargs):
            self.args = args

        def communicate(self):
            status = {"apiVersion": "client.authentication.k8s.io/v1beta1", "kind": "ExecCredential"}
            return json.dumps({**status, "status": {"token": "from-plugin"}}), ""

        def wait(self):
            return 0

    monkeypatch.setattr("kubernetes.config.exec_provider.subprocess.Popen", Process)
    cluster = cluster_from_secret(_secret("eks", kubeconfig=_kubeconfig(EXEC_USER)), "secret", ["/opt/kube-power/bin/plugin"])
    assert cluster.api_client.configuration.api_key["BearerToken"] == "Bearer from-plugin"


@pytest.mark.parametrize(
    "user,cluster,message",
    [
        ({"auth-provider": {"name": "gcp", "config": {"cmd-path": "/bin/sh"}}}, None, "auth-provider is not supported"),
        ({"tokenFile": "/var/run/secrets/kubernetes.io/serviceaccount/token"}, None, "tokenFile .* put the content in token"),
        ({"client-certificate": "/etc/x.crt", "client-key": "/etc/x.key"}, None, "client-certificate .* client-certificate-data"),
        ({"token": "t"}, {"server": "https://k:6443", "certificate-authority": "/etc/ca.crt"}, "certificate-authority"),
    ],
)
def test_kubeconfig_local_files_and_auth_providers_refused(user, cluster, message):
    with pytest.raises(ValueError, match=message):
        cluster_from_secret(_secret("lab", kubeconfig=_kubeconfig(user, cluster)), "secret")


def test_kubeconfig_not_a_mapping():
    with pytest.raises(ValueError, match="not a YAML mapping"):
        cluster_from_secret(_secret("lab", kubeconfig="just text"), "secret")


def test_refused_exec_kubeconfig_reported_in_discovery():
    registry = FakeRegistry([_secret("eks", name="eks", kubeconfig=_kubeconfig(EXEC_USER))])
    clusters, statuses = registry.discover()
    assert clusters == []
    assert "clusters.execCommands" in statuses[0].message


class FakeRegistry(ClusterRegistry):
    def __init__(self, secrets):
        super().__init__(ClustersSettings(in_cluster=False, namespace="kube-power", list_secrets=True))
        self.secrets = secrets

    def _list_secrets(self, namespace, selector):
        return self.secrets

    def probe(self, cluster):
        from kube_power.clusters import ClusterStatus

        return ClusterStatus(cluster.name, cluster.server, cluster.source, reachable=True)


def test_discover_skips_bad_secrets_and_duplicates():
    good = _secret("a", name="a", server="https://a", config="{}")
    dup = _secret("b", name="b", server="https://a/", config="{}")
    bad = _secret("c", name="c")
    clusters, statuses = FakeRegistry([good, dup, bad]).discover()
    assert [c.name for c in clusters] == ["a"]
    assert [(s.name, s.reachable) for s in statuses] == [("c", False), ("a", True)]


def test_argocd_config_tls_and_basic_auth():
    import base64 as b64

    from kube_power.clusters import api_client_from_argocd_config

    pem = b64.b64encode(b"-----BEGIN CERTIFICATE-----\n").decode()
    api = api_client_from_argocd_config(
        "https://x:6443",
        {
            "username": "u",
            "password": "p",
            "tlsClientConfig": {"caData": pem, "certData": pem, "keyData": pem, "serverName": "x"},
        },
    )
    conf = api.configuration
    assert conf.api_key["authorization"].startswith("Basic ")
    assert conf.verify_ssl and conf.ssl_ca_cert and conf.cert_file and conf.key_file
    assert conf.tls_server_name == "x"


def test_exec_auth_is_rejected():
    import pytest

    from kube_power.clusters import api_client_from_argocd_config

    with pytest.raises(ValueError, match="not supported"):
        api_client_from_argocd_config("https://x", {"execProviderConfig": {"command": "aws"}})


def test_discover_in_cluster_and_argocd_secrets(monkeypatch):
    from kube_power import clusters as clusters_module
    from kube_power.clusters import ClusterStatus

    calls = []

    class Registry(ClusterRegistry):
        def local_client(self):
            return client.ApiClient(client.Configuration(host="https://local"))

        def _list_secrets(self, namespace, selector):
            calls.append((namespace, selector))
            if "argocd" in selector:
                # ArgoCD's own in-cluster secret must not duplicate the local cluster
                return [_secret("argo-local", name="in", server="https://kubernetes.default.svc", config="{}")]
            raise client.ApiException(status=403, reason="Forbidden")

        def probe(self, cluster):
            return ClusterStatus(cluster.name, cluster.server, cluster.source, reachable=True)

    monkeypatch.setattr(clusters_module, "current_namespace", lambda: "kube-power")
    clusters, statuses = Registry(ClustersSettings(list_secrets=True, use_argocd_secrets=True)).discover()
    assert [c.name for c in clusters] == ["in-cluster"]
    assert calls[0][0] == "kube-power" and calls[1][0] == "argocd"
    assert statuses[0].message == "Forbidden"


def test_discover_named_secrets(monkeypatch):
    from kube_power.clusters import ClusterStatus

    named = {
        "prod-creds": _secret("prod-creds", name="prod", server="https://prod", config="{}"),
        "labelled": _secret("labelled", name="a", server="https://a", config="{}"),
    }

    class Registry(ClusterRegistry):
        def local_client(self):
            return client.ApiClient(client.Configuration(host="https://local"))

        def _list_secrets(self, namespace, selector):
            return [named["labelled"]]

        def _read_secret(self, namespace, name):
            assert namespace == "kube-power"
            if name not in named:
                raise client.ApiException(status=404, reason="Not Found")
            return named[name]

        def probe(self, cluster):
            return ClusterStatus(cluster.name, cluster.server, cluster.source, reachable=True)

    settings = ClustersSettings(
        in_cluster=False, namespace="kube-power", secret_names=["prod-creds", "labelled", "missing"], list_secrets=True
    )
    clusters, statuses = Registry(settings).discover()
    assert [c.name for c in clusters] == ["prod", "a"]  # the listed copy of "labelled" is skipped (same server)
    assert ("missing", "Not Found") in [(s.name, s.message) for s in statuses]


class NamedOnlyRegistry(ClusterRegistry):
    """Fails on any list: reading by name must never list Secrets."""

    def __init__(self, settings, secrets):
        super().__init__(settings)
        self.secrets = secrets
        self.reads = []

    def local_client(self):
        return client.ApiClient(client.Configuration(host="https://local"))

    def _list_secrets(self, namespace, selector):
        raise AssertionError(f"secrets listed in {namespace}")

    def _read_secret(self, namespace, name):
        self.reads.append((namespace, name))
        return self.secrets[name]

    def probe(self, cluster):
        from kube_power.clusters import ClusterStatus

        return ClusterStatus(cluster.name, cluster.server, cluster.source, reachable=True)


def test_secrets_read_by_name_only_by_default():
    secrets = {"prod": _secret("prod", name="prod", server="https://prod", config="{}")}
    settings = ClustersSettings(in_cluster=False, namespace="kube-power", secret_names=["prod"])
    clusters, _ = NamedOnlyRegistry(settings, secrets).discover()
    assert [c.name for c in clusters] == ["prod"]


def test_argocd_secrets_read_by_name():
    secrets = {
        "prod": _secret("prod", name="prod", server="https://prod", config="{}"),
        "cluster-argo-1": _secret("cluster-argo-1", name="argo", server="https://argo", config="{}"),
    }
    settings = ClustersSettings(
        in_cluster=False,
        namespace="kube-power",
        secret_names=["prod"],
        use_argocd_secrets=True,
        argocd_namespace="gitops",
        argocd_secret_names=["cluster-argo-1"],
    )
    registry = NamedOnlyRegistry(settings, secrets)
    clusters, _ = registry.discover()
    assert [(c.name, c.source) for c in clusters] == [("prod", "secret"), ("argo", "argocd-secret")]
    assert registry.reads == [("kube-power", "prod"), ("gitops", "cluster-argo-1")]


def test_read_secret_without_local_client():
    class Registry(ClusterRegistry):
        def local_client(self):
            return None

    assert Registry(ClustersSettings()).discover() == ([], [])
    assert Registry(ClustersSettings())._read_secret("ns", "s") is None


def test_probe_reports_errors(monkeypatch):
    cluster = cluster_from_secret(_secret("s", name="p", server="https://127.0.0.1:1", config="{}"), "secret")
    status = ClusterRegistry(ClustersSettings(request_timeout=1)).probe(cluster)
    assert status.reachable is False and status.message


def test_current_namespace(monkeypatch, tmp_path):
    from kube_power import clusters as clusters_module

    monkeypatch.setattr(clusters_module, "SA_NAMESPACE_FILE", str(tmp_path / "missing"))
    monkeypatch.setenv("POD_NAMESPACE", "tools")
    assert clusters_module.current_namespace() == "tools"
    (tmp_path / "ns").write_text("kube-power\n")
    monkeypatch.setattr(clusters_module, "SA_NAMESPACE_FILE", str(tmp_path / "ns"))
    assert clusters_module.current_namespace() == "kube-power"


def test_clusters_probed_in_parallel():
    import threading

    from kube_power.clusters import ClusterStatus

    secrets = {f"c{i}": _secret(f"c{i}", name=f"c{i}", server=f"https://c{i}", config="{}") for i in range(4)}
    barrier = threading.Barrier(4, timeout=5)  # every probe waits for the 3 others: fails if run one by one

    class Registry(NamedOnlyRegistry):
        def probe(self, cluster):
            barrier.wait()
            return ClusterStatus(cluster.name, cluster.server, cluster.source, reachable=cluster.name != "c2")

    settings = ClustersSettings(in_cluster=False, namespace="kube-power", secret_names=list(secrets))
    clusters, statuses = Registry(settings, secrets).discover()
    assert [c.name for c in clusters] == ["c0", "c1", "c2", "c3"]
    assert [(s.name, s.reachable) for s in statuses] == [("c0", True), ("c1", True), ("c2", False), ("c3", True)]


def _versioned(secret_name, version, **data):
    secret = _secret(secret_name, **data)
    secret.metadata.resource_version = version
    return secret


def test_clients_reused_while_secret_unchanged(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    ca = base64.b64encode(b"-----BEGIN CERTIFICATE-----\n").decode()
    cfg = json.dumps({"bearerToken": "t", "tlsClientConfig": {"caData": ca}})
    secrets = {"prod": _versioned("prod", "1", name="prod", server="https://prod", config=cfg)}
    settings = ClustersSettings(in_cluster=False, namespace="kube-power", secret_names=["prod"])
    registry = NamedOnlyRegistry(settings, secrets)

    first, _ = registry.discover()
    again, _ = registry.discover()
    assert again[0] is first[0]  # same client, no new certificate file
    assert len(os.listdir(tmp_path)) == 1

    secrets["prod"] = _versioned("prod", "2", name="prod", server="https://prod", config=cfg)  # rotated token
    changed, _ = registry.discover()
    assert changed[0] is not first[0]
    assert first[0].files == [] and len(os.listdir(tmp_path)) == 1  # the old one closed, its file deleted

    registry.settings.secret_names = []  # Secret gone
    assert registry.discover()[0] == []
    assert os.listdir(tmp_path) == []


def test_argocd_exec_refused_before_writing_files(tmp_path, monkeypatch):
    import os

    import pytest

    from kube_power.clusters import api_client_from_argocd_config

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    ca = base64.b64encode(b"ca").decode()
    with pytest.raises(ValueError, match="not supported"):
        api_client_from_argocd_config("https://x", {"execProviderConfig": {}, "tlsClientConfig": {"caData": ca}})
    with pytest.raises(ValueError):  # bad key data after the CA file was written: no file left behind
        cluster_from_secret(
            _secret(
                "s",
                name="s",
                server="https://x",
                config=json.dumps({"tlsClientConfig": {"caData": ca, "certData": ca, "keyData": "a"}}),
            ),
            "secret",
        )
    assert os.listdir(tmp_path) == []


# --- where the Applications of each cluster live -------------------------------------------------------


def _app(name, server="", dest_name=""):
    return {"metadata": {"name": name}, "spec": {"destination": {"server": server, "name": dest_name}}}


def _cluster(name, server, argocd=None):
    from kube_power.clusters import Cluster
    from kube_power.config import ArgocdSettings

    return Cluster(name, server, "secret", client.ApiClient(client.Configuration(host=server)), argocd=argocd or ArgocdSettings())


def test_local_argocd_selects_its_own_apps():
    from kube_power.clusters import application_selector

    cluster = _cluster("lab", "https://lab:6443")
    selects = application_selector(cluster)
    assert selects(_app("a", server="https://kubernetes.default.svc"))
    assert selects(_app("b", dest_name="in-cluster"))
    assert selects(_app("c", server="https://lab:6443/"))
    assert selects(_app("d"))  # no destination: Argo CD's default, the cluster itself
    # an Application of this Argo CD deploying to another cluster is that cluster's, not scaled here
    assert not selects(_app("e", server="https://prod:6443"))


def test_central_argocd_filters_by_destination():
    from kube_power.clusters import application_selector
    from kube_power.config import ArgocdSettings

    cluster = _cluster("lab", "https://a:6443", ArgocdSettings(cluster="hub"))
    selects = application_selector(cluster)
    assert selects(_app("a", server="https://a:6443"))
    assert not selects(_app("b", server="https://b:6443"))
    assert selects(_app("c", dest_name="lab"))
    assert not selects(_app("d", server="https://kubernetes.default.svc"))  # the hub's own apps
    assert not selects(_app("e", dest_name="in-cluster"))


def test_argocd_client_uses_named_cluster():
    from kube_power.config import ArgocdSettings, ClusterOverride, ClustersSettings

    settings = ClustersSettings(
        in_cluster=False,
        namespace="kube-power",
        secret_names=["hub", "lab"],
        overrides={"lab": ClusterOverride(argocd=ArgocdSettings(cluster="hub", namespace="gitops", url="https://argo"))},
    )
    secrets = {
        "hub": _secret("hub", name="hub", server="https://hub", config="{}"),
        "lab": _secret("lab", name="lab", server="https://lab", config="{}"),
    }
    registry = NamedOnlyRegistry(settings, secrets)
    clusters = registry.clusters()
    hub, lab = clusters
    assert lab.argocd.url == "https://argo"
    api, namespace = registry.argocd_client(lab)
    assert api is hub.api_client and namespace == "gitops"
    api, namespace = registry.argocd_client(hub)
    assert api is hub.api_client and namespace == "argocd"
    assert registry.get("lab") is lab and registry.get("nope") is None
    assert [s.name for s in registry.statuses()] == ["hub", "lab"]


def test_argocd_client_unknown_cluster():
    from kube_power.config import ArgocdSettings

    registry = ClusterRegistry(ClustersSettings(in_cluster=False))
    with pytest.raises(LookupError, match="argocd.cluster 'hub'"):
        registry.argocd_client(_cluster("lab", "https://lab", ArgocdSettings(cluster="hub")))


def test_prometheus_and_argocd_from_settings():
    from kube_power.config import ArgocdSettings, PrometheusSettings

    settings = ClustersSettings(
        in_cluster=False,
        namespace="kube-power",
        secret_names=["lab"],
        argocd=ArgocdSettings(url="https://argo.lab"),
        prometheus=PrometheusSettings(url="http://prom:9090"),
    )
    registry = NamedOnlyRegistry(settings, {"lab": _secret("lab", name="lab", server="https://lab", config="{}")})
    (lab,) = registry.clusters()
    assert lab.prometheus_url == "http://prom:9090" and lab.argocd.url == "https://argo.lab"


def test_in_cluster_named_from_settings():
    class Registry(ClusterRegistry):
        def local_client(self):
            return client.ApiClient(client.Configuration(host="https://local"))

        def probe(self, cluster):
            return ClusterStatus(cluster.name, cluster.server, cluster.source, reachable=True)

    from kube_power.clusters import ClusterStatus

    (local,) = Registry(ClustersSettings(in_cluster_name="k3s")).clusters()
    assert local.name == "k3s" and local.source == "in-cluster"


def test_unreachable_cluster_kept_out_but_reported():
    from kube_power.clusters import ClusterStatus

    class Registry(NamedOnlyRegistry):
        def probe(self, cluster):
            return ClusterStatus(cluster.name, cluster.server, cluster.source, reachable=cluster.name == "a", message="down")

    secrets = {n: _secret(n, name=n, server=f"https://{n}", config="{}") for n in ("a", "b")}
    registry = Registry(ClustersSettings(in_cluster=False, namespace="kube-power", secret_names=["a", "b"]), secrets)
    clusters, statuses = registry.discover()
    assert [c.name for c in clusters] == ["a", "b"]  # both returned: the caller retries the unreachable one
    assert [(s.name, s.reachable) for s in statuses] == [("a", True), ("b", False)]


def test_unreachable_messages():
    from kube_power.clusters import cluster_unreachable_message

    class Api(Exception):
        status = 401
        reason = "Unauthorized"

    assert "token" in cluster_unreachable_message(Api(), "https://x")
    Api.status = 403
    assert "not allowed" in cluster_unreachable_message(Api(), "https://x")
    assert "TLS error" in cluster_unreachable_message(Exception("CERTIFICATE_VERIFY_FAILED"), "https://x")
    assert "cannot reach https://x" in cluster_unreachable_message(TimeoutError(), "https://x")
