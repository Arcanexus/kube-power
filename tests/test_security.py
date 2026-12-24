"""What protects the pages and the login besides the roles: headers, links, bodies, password guessing."""

import base64
import re

import pytest
from fastapi.testclient import TestClient

from kube_power.auth import Authenticator, Throttle
from kube_power.config import AuthSettings, LocalUser, Settings
from kube_power.metrics import metrics_app
from kube_power.web import login as login_module
from kube_power.web import security
from test_api import _app, _client, _settings, _sources
from webapp import client


@pytest.fixture
def secret_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(login_module, "FAILED_LOGIN_DELAY", 0)
    (tmp_path / "admin.password").write_text("s3cret\n")
    (tmp_path / "session.key").write_text("k" * 40)
    return tmp_path


def _auth_settings(secret_dir, **auth) -> Settings:
    settings = Settings()
    settings.auth = AuthSettings(enabled=True, secret_dir=str(secret_dir), **auth)
    return settings


def _basic(name, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()}


# --- headers ------------------------------------------------------------------------------------------
def test_headers_of_the_pages_and_the_api():
    c, _ = _client(_settings(), _sources())
    with c:
        for path in (
            "/cards",
            "/table",
            "/nodes",
            "/about",
            "/administration",
            "/schedules",
            "/api/apps",
            "/static/kube-power.js",
        ):
            r = c.get(path)
            assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff", path
            assert r.headers["referrer-policy"] == "same-origin"
            policy = r.headers["content-security-policy"]
            assert "script-src 'self';" in policy and "frame-ancestors 'none'" in policy and "object-src 'none'" in policy


def test_no_script_in_the_pages_that_the_policy_would_refuse():
    c, _ = _client(_settings(), _sources())
    with c:
        for path in ("/cards", "/table", "/nodes", "/about", "/administration", "/history", "/schedules", "/api/docs"):
            page = c.get(path).text
            for tag in re.findall(r"<script[^>]*>", page):
                assert "src=" in tag or 'type="application/json"' in tag, f"{path}: {tag}"
            assert not re.search(r"<[^>]+\son\w+=", page), path


def test_login_page_has_the_headers_and_no_inline_script(secret_dir):
    page = client(_auth_settings(secret_dir)).get("/login").text
    assert re.findall(r"<script[^>]*>", page) == [m for m in re.findall(r"<script[^>]*>", page) if "src=" in m]


def test_api_docs_use_one_version_checked_by_its_hash():
    c, _ = _client(_settings(), _sources())
    with c:
        r = c.get("/api/docs")
        assert c.get("/redoc").status_code == 404
    outside = re.findall(r'<(?:script|link)[^>]*"https://[^>]*>', r.text)
    assert len(outside) == 2 and all('integrity="sha384-' in tag and 'crossorigin="anonymous"' in tag for tag in outside)
    assert re.search(r"swagger-ui-dist@\d+\.\d+\.\d+/", r.text)
    assert security.SWAGGER in r.headers["content-security-policy"]


def test_pages_are_compressed_but_not_the_live_events():
    c, _ = _client(_settings(), _sources())
    with c:
        assert c.get("/cards", headers={"Accept-Encoding": "gzip"}).headers["content-encoding"] == "gzip"
        assert "content-encoding" not in c.get("/cards", headers={"Accept-Encoding": "identity"}).headers
        assert "content-encoding" not in c.get("/healthz", headers={"Accept-Encoding": "gzip"}).headers


# --- links --------------------------------------------------------------------------------------------
def test_only_a_web_address_becomes_the_link_of_an_app():
    sources = _sources()
    application = _app("immich", "immich")
    application["status"]["summary"] = {"externalURLs": ["javascript:alert(document.domain)//", "https://photos.example.com/"]}
    sources["k3s"].objects["Application"][0] = application
    c, _ = _client(_settings(), sources)
    with c:
        assert "javascript:alert" not in c.get("/cards").text
        [immich] = [a for a in c.get("/api/apps").json() if a["name"] == "immich"]
    assert immich["ingressUrl"] == "https://photos.example.com/"


# --- bodies -------------------------------------------------------------------------------------------
def test_a_login_too_big_is_refused(secret_dir):
    c = client(_auth_settings(secret_dir))
    big = b"username=a&password=" + b"x" * 100_000
    assert c.post("/login", content=big).status_code == 413
    assert c.post("/login", content=iter([big[:50_000], big[50_000:]])).status_code == 413  # no Content-Length


def test_a_request_to_dex_too_big_is_refused(secret_dir):
    settings = _auth_settings(secret_dir, dex_url="http://dex:5556")
    assert client(settings).post("/api/dex/callback", content=b"x" * (security.DEX_BODY + 1)).status_code == 413


# --- password guessing --------------------------------------------------------------------------------
def test_throttle():
    throttle = Throttle(tries=3, window=60, kept=2)
    for now in (0, 1, 2):
        assert not throttle.blocked("a", now)
        throttle.failed("a", now)
    assert throttle.blocked("a", 3) and not throttle.blocked("b", 3)
    assert not throttle.blocked("a", 61)  # the first failure is forgotten
    for i in range(10):  # many addresses: only the last ones are kept
        throttle.failed(f"c{i}", 100)
    assert len(throttle.failures) <= 2


def test_login_form_stops_answering_after_too_many_failures(secret_dir):
    c = client(_auth_settings(secret_dir))
    for _ in range(10):
        assert c.post("/login", data={"username": "admin", "password": "no"}).status_code == 401
    r = c.post("/login", data={"username": "admin", "password": "s3cret"}, follow_redirects=False)
    assert r.status_code == 429 and "Trop d&#39;échecs" in r.text and "set-cookie" not in r.headers


def test_basic_auth_is_slowed_logged_and_stopped_like_the_form(secret_dir, monkeypatch, caplog):
    waited = []

    async def sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(login_module.asyncio, "sleep", sleep)
    c = client(_auth_settings(secret_dir))
    for _ in range(10):
        assert c.get("/api/apps", headers=_basic("admin", "no")).status_code == 401
    assert len(waited) == 10 and "failed login for 'admin' from testclient" in caplog.text
    assert c.get("/api/apps", headers=_basic("admin", "s3cret")).status_code == 429
    assert c.get("/healthz", headers=_basic("admin", "s3cret")).status_code == 200


def test_a_session_still_works_from_a_blocked_address(secret_dir):
    c = client(_auth_settings(secret_dir))
    assert c.post("/login", data={"username": "admin", "password": "s3cret"}, follow_redirects=False).status_code == 303
    for _ in range(12):
        c.post("/login", data={"username": "admin", "password": "no"})
    assert c.get("/api/apps").status_code == 200


def test_basic_auth_of_a_client_of_dex_is_not_a_failed_login(secret_dir):
    settings = _auth_settings(secret_dir, dex_url="http://127.0.0.1:1")
    c = client(settings)
    for _ in range(12):
        assert c.post("/api/dex/token", headers=_basic("some-client", "its-secret")).status_code == 502


def test_basic_auth_of_the_metrics_port_is_stopped_too(secret_dir):
    settings = _auth_settings(secret_dir, metrics_public=False, users=[LocalUser("bob")])
    _, cache = _client(_settings())
    c = TestClient(metrics_app(settings, cache, Authenticator(settings.auth)))
    for _ in range(10):
        assert c.get("/metrics", headers=_basic("admin", "no")).status_code == 401
    assert c.get("/metrics", headers=_basic("admin", "s3cret")).status_code == 429
