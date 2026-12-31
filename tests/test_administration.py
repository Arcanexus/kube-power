import dataclasses
import re

import pytest
import yaml

from kube_power.clusters import ClusterStatus
from kube_power.config import (
    ApiKey,
    ArgocdSettings,
    AuthSettings,
    ClusterOverride,
    McpOauthSettings,
    NotificationTarget,
    PrometheusSettings,
    ScheduleRule,
    Settings,
    load_settings,
)
from kube_power.web import administration, i18n
from test_api import BOB, _bob, _client, _settings

ADMIN = ("admin", "s3cret")


def _rows(settings):
    return {key: (lines, changed) for _, rows in administration.sections(settings) for key, lines, changed in rows}


def _main(page):
    return page.split("<main", 1)[1]


@pytest.fixture
def full():
    """Every place of the configuration where someone could have written a secret."""
    settings = _settings()
    settings.notifications.targets = [
        NotificationTarget("phone", "ntfy", url="https://hunter2.test", topic="hunter2-topic", token_file="/etc/ntfy/token"),
        NotificationTarget("bot", "telegram", chat_id="hunter2-chat", token_file="/etc/telegram/token"),
    ]
    settings.auth.oidc.client_id = "hunter2-client"
    prometheus = PrometheusSettings(url="https://me:hunter2@prometheus.test/p?key=hunter2", headers={"X-Scope-OrgID": "hunter2"})
    settings.clusters.prometheus = prometheus
    settings.clusters.overrides = {"my_lab": ClusterOverride(ArgocdSettings(url="https://u:hunter2@argo.test"), prometheus)}
    return settings


def test_no_secret_on_any_tab(full):
    c, _ = _client(full)
    with c:
        for tab in administration.TABS:
            page = c.get(f"/administration?tab={tab}")
            assert page.status_code == 200 and "hunter2" not in page.text, tab
        page = c.get("/administration").text
    # what says where it comes from stays
    assert "/etc/ntfy/token" in page and "prometheus.test/p" in page and "X-Scope-OrgID" in page and "argo.test" in page
    assert administration.MASK in page


def test_urls_without_credentials():
    clean = administration._without_credentials
    assert clean("https://argocd.example.com/x") == "https://argocd.example.com/x"
    assert clean("just text, 10.0.0.0/8") == "just text, 10.0.0.0/8"
    assert clean("https://token@h:1/p") == "https://••••••@h:1/p"
    assert clean("https://[oops") == administration.MASK


def test_every_setting_is_there_and_the_yaml_reads_back(tmp_path):
    settings = Settings()
    assert {name for name, _ in administration.sections(settings)} == {
        "general",
        *(f.name for f in dataclasses.fields(Settings) if dataclasses.is_dataclass(getattr(settings, f.name))),
        "operators",
    }
    settings = _settings()
    settings.clusters.overrides = {"my_lab": ClusterOverride()}
    text = administration.as_yaml(settings)
    assert list(yaml.safe_load(text)["clusters"]["overrides"]) == ["my_lab"]  # a name, not a key to rewrite
    (tmp_path / "config.yaml").write_text(text)
    assert administration.as_yaml(load_settings(str(tmp_path / "config.yaml"))).startswith("logs:")


def test_changed_values(monkeypatch, tmp_path):
    monkeypatch.setenv("KUBE_POWER_NAMESPACE", "power")
    monkeypatch.delenv("KUBE_POWER_LOG_LEVEL", raising=False)
    settings = load_settings(str(tmp_path / "none"))
    settings.protected_namespaces.append("power")
    assert [key for key, (_, changed) in _rows(settings).items() if changed] == []
    settings.protected.append("ingress-nginx")
    settings.timeouts.stop, settings.timeouts.start = 7200, 90
    settings.clusters.in_cluster = False
    settings.clusters.overrides = {"lab": ClusterOverride(ArgocdSettings(url="https://argo.test"))}
    settings.schedules.rules = [ScheduleRule("night", "stop", "0 23 * * *", apps=["lab-*"])]
    rows = _rows(settings)
    assert rows["protected"] == (["argocd, kube-power, ingress-nginx"], True)
    assert rows["timeouts.stop"] == (["2h"], True) and rows["timeouts.start"] == (["90s"], True)
    assert rows["clusters.inCluster"] == (["false"], True) and rows["auth.sessionDuration"] == (["1d"], False)
    assert rows["clusters.overrides.lab.argocd.url"] == (["https://argo.test"], True)
    assert "clusters.overrides.lab.prometheus.url" not in rows and rows["operators"] == ([], False)
    (rule,), changed = rows["schedules.rules"]
    assert changed and "name: night" in rule and "until" not in rule


def test_settings_tab_and_its_link():
    c, _ = _client(_settings())
    with c:
        page = c.get("/administration?cluster=k3s&tab=nope").text
        assert "<title>kube-power · Administration</title>" in page and 'href="administration?cluster=k3s"' in page
        assert re.search(r'tab=settings&amp;cluster=k3s" aria-current="page"', page)
        assert "Délais" in page and "operators.n8n.namespaces" in page and "Configuration en YAML" in page
        assert "<form" not in _main(page) and "<button" not in _main(page)  # read only


def test_needs_the_settings_permission(secret_dir, monkeypatch):
    c, _ = _client(_bob(secret_dir, monkeypatch))
    with c:
        assert c.get("/administration", follow_redirects=False).status_code == 303  # to the login page
        assert c.get("/administration", auth=BOB).status_code == 403
        assert 'href="administration' not in c.get("/cards", auth=BOB).text
        assert 'href="administration' in c.get("/cards", auth=ADMIN).text
        assert c.get("/administration", auth=ADMIN).status_code == 200


def test_clusters_tab(secret_dir, monkeypatch):
    c, cache = _client(_bob(secret_dir, monkeypatch, ("settings",)))
    broken = ClusterStatus("broken", "", "argocd-secret", message="invalid config")
    known = cache.registry.statuses
    cache.registry.statuses = lambda: [*known(), broken]
    cache.settings.clusters.argocd.url = "https://argocd.example.com/"
    cache.mark_down("lab", RuntimeError("connection refused"))
    with c:
        page = _main(c.get("/administration?tab=clusters", auth=ADMIN).text)
        assert "https://k3s" in page and "v1.35.2+k3s1" in page and 'href="https://argocd.example.com/"' in page
        assert "connection refused" in page and "invalid config" in page and "depuis un Secret Argo CD" in page
        assert page.count("badge-ok") == 1 and page.count("badge-err") == 2
        assert "https://k3s" not in _main(c.get("/administration?tab=clusters&cluster=lab", auth=ADMIN).text)
        # a role limited to lab
        page = _main(c.get("/administration?tab=clusters", auth=BOB).text)
        assert "https://lab" in page and "k3s" not in page.replace("v1.35.2+k3s1", "") and "broken" not in page
        cache.registry.statuses = list
        assert "Aucun cluster." in c.get("/administration?tab=clusters", auth=ADMIN).text


def test_api_tab(secret_dir, tmp_path):
    c, _ = _client(_settings())
    with c:
        assert "La connexion est désactivée" in c.get("/administration?tab=api").text
    value = "kp_" + "a" * 40
    (tmp_path / "good").write_text(value)
    (tmp_path / "bad").write_text("not-a-key")
    settings = _settings()
    settings.auth = AuthSettings(enabled=True, secret_dir=str(secret_dir))
    c, _ = _client(settings)
    with c:
        assert "Aucune clé d&#39;API" in c.get("/administration?tab=api", auth=ADMIN).text
    settings.auth.api_keys = [
        ApiKey("homepage", key_file=str(tmp_path / "good")),
        ApiKey("old", key_file=str(tmp_path / "good"), expires="2020-01-31"),
        ApiKey("odd", key_file=str(tmp_path / "bad")),
        ApiKey("lost", key_file=str(tmp_path / "nowhere")),
    ]
    with c:
        page = _main(c.get("/administration?tab=api", auth=ADMIN).text)
    assert value not in page and "not-a-key" not in page
    rows = re.findall(r"<strong>(\w+)</strong>.*?</svg>([^<]+)</span>", page, re.S)
    assert rows == [("homepage", "valide"), ("old", "expirée"), ("odd", "mauvais format"), ("lost", "clé absente")]
    assert "2020-01-31" in page and "jamais" in page


def test_mcp_on_the_api_tab(secret_dir):
    settings = _settings()
    settings.auth = AuthSettings(enabled=True, secret_dir=str(secret_dir))
    c, _ = _client(settings)
    with c:
        page = _main(c.get("/administration?tab=api", auth=ADMIN).text)
        assert "Serveur MCP" in page and "mcp.enabled" in page and "claude mcp add" not in page
    settings.mcp.enabled = True
    c, _ = _client(settings)
    with c:
        page = _main(c.get("/administration?tab=api", auth=ADMIN).text)
        assert "<code>http://testserver/mcp</code>" in page and "désactivé" in page and "--client-id" not in page
        assert "claude mcp add --transport http kube-power http://testserver/mcp --header" in page
    settings.auth.url = "https://kp.example.com"
    settings.auth.oidc.issuer = "https://idp/ui/"
    settings.mcp.oauth = McpOauthSettings(enabled=True, client_id="kp-mcp", issuer="https://idp/mcp/")
    c, _ = _client(settings)
    with c:
        page = _main(c.get("/administration?tab=api", auth=ADMIN).text)
        assert "https://idp/mcp/" in page and "lecture seule" in page
        assert "--client-id kp-mcp --callback-port 3118 kube-power https://kp.example.com/mcp" in page
        settings.mcp.oauth.power = True
        assert "lecture seule" not in _main(c.get("/administration?tab=api", auth=ADMIN).text)


def test_every_section_and_tab_has_its_text():
    for texts in i18n.LOCALES.values():
        assert {f"admin.section.{name}" for name, _ in administration.sections(Settings())} <= texts.keys()
        assert {f"admin.tab.{tab}" for tab in administration.TABS} <= texts.keys()
