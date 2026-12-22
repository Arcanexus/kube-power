"""A small app with the login, CSRF protection and Dex of kube-power, and routes like the real ones."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from kube_power.auth import Authenticator
from kube_power.config import Settings
from kube_power.web.csrf import add_csrf_protection
from kube_power.web.dex import add_dex_proxy
from kube_power.web.i18n import add_language
from kube_power.web.login import add_login, current_user, sees


def make_app(settings: Settings) -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def home():
        user = current_user()
        return {"user": user.name if user else None, "role": user.role if user else None}

    @app.get("/api/apps")
    async def apps():
        return [c for c in ("k3s", "lab") if sees(c)]

    @app.post("/api/clusters/{cluster}/apps/{name}/stop", status_code=202)
    async def stop(cluster: str, name: str):
        return {"state": "stopping"}

    @app.post("/api/clusters/{cluster}/apps/{name}/start", status_code=202)
    async def start(cluster: str, name: str):
        return {"state": "starting"}

    @app.post("/api/something-else")
    async def other():
        return {}

    @app.get("/api/logs")
    async def logs():
        return []

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/metrics")
    async def metrics():
        return "kube_power_up 1"

    add_csrf_protection(app)
    if settings.auth.enabled:
        add_login(app, Authenticator(settings.auth))
        if settings.auth.dex_url:
            add_dex_proxy(app, settings.auth.dex_url, settings.auth.oidc.issuer)
    add_language(app)
    return app


def client(settings: Settings, **kwargs) -> TestClient:
    kwargs.setdefault("headers", {"Accept-Language": "fr"})
    return TestClient(make_app(settings), **kwargs)
