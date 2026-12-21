import base64

from fastapi.testclient import TestClient
from prometheus_client import generate_latest

from kube_power import annotations as ann
from kube_power.auth import Authenticator
from kube_power.config import AuthSettings, Settings
from kube_power.metrics import ACTIONS, MetricsCollector, metrics_app, state_value
from kube_power.model import AppState
from test_api import _app, _client, _settings, _sources


def _sample(text: str, name: str, **labels) -> float | None:
    wanted = ",".join(f'{k}="{v}"' for k, v in labels.items())
    for line in text.splitlines():
        if line.startswith(f"{name}{{{wanted}}}") or (not labels and line.startswith(name + " ")):
            return float(line.rsplit(" ", 1)[1])
    return None


def test_state_gauge_values():
    assert [state_value(s) for s in AppState] == [1, 2, 0, 2, 3, 2]
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations={ann.STATE: "off"})
    c, cache = _client(_settings(), sources)
    cache.stores["k3s"].objects["Application"][("argocd", "immich")]["metadata"]["annotations"][ann.REQUESTS] = (
        '{"cpu": 0.5, "mem": 1073741824}'
    )
    cache.rebuild("k3s")
    from prometheus_client import CollectorRegistry

    registry = CollectorRegistry()
    registry.register(MetricsCollector(cache))
    text = generate_latest(registry).decode()
    assert _sample(text, "kube_power_app_state", app="immich", cluster="k3s") == 0
    assert _sample(text, "kube_power_app_state", app="web", cluster="lab") == 1
    assert _sample(text, "kube_power_freed_memory_bytes", cluster="k3s") == 1073741824
    assert _sample(text, "kube_power_freed_cpu_cores", cluster="k3s") == 0.5
    assert _sample(text, "kube_power_freed_memory_bytes", cluster="lab") == 0
    assert _sample(text, "kube_power_cluster_reachable", cluster="lab") == 1
    cache.mark_down("lab", RuntimeError("down"))
    text = generate_latest(registry).decode()
    assert _sample(text, "kube_power_cluster_reachable", cluster="lab") == 0


def test_actions_counter_after_an_action():
    c, cache = _client(_settings())
    before = ACTIONS.labels("k3s", "immich", "stop", "off")._value.get()
    with c:
        import asyncio

        from test_api import HoldExecutor

        assert c.post("/api/clusters/k3s/apps/immich/stop").status_code == 202
        c.portal.call(HoldExecutor.gate.set)
        for _ in range(50):
            if ("k3s", "immich") not in cache.running:
                break
            c.portal.call(asyncio.sleep, 0.01)
    assert ACTIONS.labels("k3s", "immich", "stop", "off")._value.get() == before + 1


def test_metrics_app_and_basic_auth(secret_dir):
    _, cache = _client(_settings())
    c = TestClient(metrics_app(Settings(), cache))
    r = c.get("/metrics")
    assert r.status_code == 200 and "kube_power_app_state" in r.text and "kube_power_actions_total" in r.text
    assert c.get("/").status_code == 404
    settings = Settings()
    settings.auth = AuthSettings(enabled=True, secret_dir=str(secret_dir), metrics_public=False)
    c = TestClient(metrics_app(settings, cache, Authenticator(settings.auth)))
    assert c.get("/metrics").status_code == 401
    token = base64.b64encode(b"admin:s3cret").decode()
    assert c.get("/metrics", headers={"Authorization": f"Basic {token}"}).status_code == 200
