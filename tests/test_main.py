import asyncio
import logging

from fastapi.testclient import TestClient

from kube_power import main
from kube_power.config import AuthSettings, Settings
from test_api import Registry


class LocalRegistry(Registry):
    def __init__(self):
        super().__init__([])

    def local_client(self):
        return None


def test_build_without_cluster():
    built = main.build(Settings(), LocalRegistry())
    assert built.history is None and built.auth is None and built.core is None
    c = TestClient(built.app)
    assert c.get("/healthz").json() == {"status": "ok"}
    assert c.get("/readyz").status_code == 503  # no cluster listed yet
    assert TestClient(built.metrics).get("/metrics").status_code == 200


def test_own_namespace_is_protected(monkeypatch):
    monkeypatch.setenv("KUBE_POWER_NAMESPACE", "power")
    settings = Settings()
    settings.protected_namespaces = ["argocd"]
    main.build(settings, LocalRegistry())
    assert settings.protected_namespaces == ["argocd", "power"]


def test_serve_runs_both_ports_and_the_auth_secret(monkeypatch, tmp_path):
    served, secrets = [], []

    class Server:
        def __init__(self, config):
            self.config = config

        async def serve(self):
            served.append(self.config.port)

    async def keep(core, namespace, auth):
        secrets.append(namespace)

    monkeypatch.setattr(main.uvicorn, "Server", Server)
    monkeypatch.setattr(main, "keep_auth_secret", keep)
    monkeypatch.setenv("KUBE_POWER_NAMESPACE", "power")
    settings = Settings()
    settings.auth = AuthSettings(enabled=True, secret_dir=str(tmp_path))
    asyncio.run(main.serve(settings, LocalRegistry()))
    assert sorted(served) == [8080, 9090] and secrets == ["power"]


def test_main_loads_settings(monkeypatch):
    called = []

    async def serve(settings, registry=None, logs=None):
        called.extend([settings, logs])

    monkeypatch.setattr(main, "serve", serve)
    monkeypatch.setattr(main, "load_settings", Settings)
    main.main()
    assert isinstance(called[0], Settings) and called[1] in logging.getLogger().handlers


def _seen_through(trusted, peer, headers):
    """The scheme and the client address the app sees, behind what `serve` gives uvicorn."""
    seen = {}

    async def app(scope, receive, send):
        seen.update(scheme=scope["scheme"], client=scope["client"][0])

    settings = Settings() if trusted is None else Settings(trusted_proxies=trusted)
    config = main.web_config(app, settings)
    config.load()
    raw = [(k.encode(), v.encode()) for k, v in headers.items()]
    scope = {"type": "http", "scheme": "http", "client": (peer, 1234), "headers": raw, "method": "GET", "path": "/"}
    asyncio.run(config.loaded_app(scope, None, None))
    return seen["scheme"], seen["client"]


FORWARDED = {"x-forwarded-proto": "https", "x-forwarded-for": "203.0.113.9"}


def test_forwarded_headers_of_a_trusted_proxy_only():
    assert _seen_through(None, "10.42.0.7", FORWARDED) == ("https", "203.0.113.9")
    assert _seen_through(None, "198.51.100.4", FORWARDED) == ("http", "198.51.100.4")
    assert _seen_through(["10.42.0.0/24"], "10.42.0.7", FORWARDED) == ("https", "203.0.113.9")
    assert _seen_through(["10.42.0.0/24"], "10.42.1.7", FORWARDED) == ("http", "10.42.1.7")
    assert _seen_through([], "10.42.0.7", FORWARDED) == ("http", "10.42.0.7")
    assert _seen_through(["*"], "198.51.100.4", FORWARDED) == ("https", "203.0.113.9")
