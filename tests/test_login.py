import logging

import pytest

from kube_power.auth import COOKIE
from kube_power.config import ApiKey, AuthSettings, LocalUser, RoleSettings, Settings
from kube_power.web import login as login_module
from kube_power.web.login import required_permissions, safe_next
from webapp import client


@pytest.fixture
def secret_dir(tmp_path):
    (tmp_path / "admin.password").write_text("s3cret\n")
    (tmp_path / "session.key").write_text("k" * 40)
    return tmp_path


def _settings(secret_dir, **auth) -> Settings:
    settings = Settings()
    settings.auth = AuthSettings(enabled=True, secret_dir=str(secret_dir), **auth)
    return settings


def _login(c, name, password, next=""):
    return c.post("/login", data={"username": name, "password": password, "next": next}, follow_redirects=False)


STOP = "/api/clusters/k3s/apps/immich/stop"


def test_required_permissions():
    assert required_permissions("POST", "/api/clusters/k3s/apps/immich/stop", {}) == ("power",)
    assert required_permissions("POST", "/api/clusters/k3s/apps/immich/start", {}) == ("power",)
    assert required_permissions("POST", "/api/clusters/k3s/apps/immich/delete", {}) == ("power", "profiles", "logs", "settings")
    assert required_permissions("POST", "/api/notifications/test", {}) == ("settings",)
    assert required_permissions("POST", "/logout", {}) == ()
    assert required_permissions("GET", "/api/apps", {}) == ()
    assert required_permissions("GET", "/api/logs", {}) == ("logs",)


def test_safe_next():
    assert safe_next("table?sort=mem") == "table?sort=mem"
    for bad in ("/cards", "//evil.example", "https://evil.example", "a/../../x", "a b", "cards?x=<b>"):
        assert safe_next(bad) == "", bad


def test_login_flow(secret_dir, monkeypatch, caplog):
    monkeypatch.setattr(login_module, "FAILED_LOGIN_DELAY", 0)
    c = client(_settings(secret_dir))
    # Without a session: pages lead to the login page (relative), the API answers 401
    r = c.get("/?view=table", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "login?next=%3Fview%3Dtable"
    assert c.get("/", follow_redirects=False).headers["location"] == "login"
    r = c.get("/api/apps")
    assert r.status_code == 401 and r.headers["WWW-Authenticate"] == 'Basic realm="kube-power"'
    assert "WWW-Authenticate" not in c.get("/api/apps", headers={"Sec-Fetch-Mode": "cors"}).headers
    assert c.get("/healthz").status_code == 200 and c.get("/metrics").status_code == 200
    page = c.get("/login?next=table").text
    assert 'name="next" value="table"' in page and 'action="login"' in page and 'lang="fr"' in page

    with caplog.at_level(logging.INFO):
        c.headers["X-Forwarded-For"] = "203.0.113.9"  # uvicorn follows it, and only from a trusted proxy
        r = _login(c, "admin", "nope")
        del c.headers["X-Forwarded-For"]
    assert r.status_code == 401 and "mot de passe incorrect" in r.text and 'value="admin"' in r.text
    assert "failed login for 'admin' from testclient" in caplog.text and COOKIE not in r.cookies

    r = _login(c, "admin", "s3cret", "table?sort=cpu")
    assert r.status_code == 303 and r.headers["location"] == "./table?sort=cpu"
    assert "HttpOnly" in r.headers["set-cookie"] and "SameSite=lax" in r.headers["set-cookie"]
    assert "kube_power_session" in r.headers["set-cookie"]
    assert c.get("/").json() == {"user": "admin", "role": "admin"}
    with caplog.at_level(logging.DEBUG):  # the line everyone reads is the one of the action, with the app
        assert c.post(STOP).status_code == 202
    assert f"admin (admin): POST {STOP}" in caplog.text

    r = c.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "login"
    c.cookies.clear()
    assert c.get("/", follow_redirects=False).status_code == 303


def test_power_permission_required(secret_dir, monkeypatch, caplog):
    monkeypatch.setenv("BOB_PASSWORD", "bobpw")
    c = client(_settings(secret_dir, users=[LocalUser("bob", password_env="BOB_PASSWORD")]))
    assert _login(c, "bob", "bobpw").status_code == 303
    with caplog.at_level(logging.WARNING):
        r = c.post(STOP)
    assert r.status_code == 403 and r.json() == {"detail": "permission power needed"}
    assert "bob (readonly) not allowed to POST" in caplog.text
    assert c.post("/api/clusters/k3s/apps/immich/start").status_code == 403
    assert c.get("/api/apps").status_code == 200  # reading is allowed
    assert c.get("/api/logs").status_code == 403


def test_custom_roles_and_clusters(secret_dir, monkeypatch):
    monkeypatch.setenv("BOB_PASSWORD", "bobpw")
    roles = {"lab-ops": RoleSettings(["power"], ["lab"])}
    c = client(_settings(secret_dir, roles=roles, users=[LocalUser("bob", "lab-ops", password_env="BOB_PASSWORD")]))
    assert _login(c, "bob", "bobpw").status_code == 303
    assert c.get("/api/apps").json() == ["lab"]
    assert c.post("/api/clusters/lab/apps/web/stop").status_code == 202
    assert c.post("/api/something-else").status_code == 403  # not listed: every permission needed
    c.cookies.clear()
    assert c.get("/api/apps", auth=("admin", "s3cret")).json() == ["k3s", "lab"]


def test_basic_auth_anonymous_and_metrics(secret_dir):
    c = client(_settings(secret_dir, anonymous_role="readonly", metrics_public=False))
    assert c.get("/").json() == {"user": "anonymous", "role": "readonly"}
    assert c.post(STOP).status_code == 403
    assert c.get("/metrics").status_code == 200  # anonymous readonly is a user
    assert c.post(STOP, auth=("admin", "s3cret")).status_code == 202
    c = client(_settings(secret_dir, metrics_public=False))
    assert c.get("/metrics").status_code == 401
    assert c.get("/metrics", auth=("admin", "s3cret")).status_code == 200


def test_login_without_secret(tmp_path):
    c = client(_settings(tmp_path))
    r = _login(c, "admin", "x")
    assert r.status_code == 503 and "crée son Secret" in r.text


def test_login_page_in_english(secret_dir):
    c = client(_settings(secret_dir), headers={"Accept-Language": "en-US,en"})
    r = c.get("/login")
    assert 'lang="en"' in r.text and "Password" in r.text and "admin.password" in r.text
    r = c.post("/login", data={"username": "admin", "password": "nope"})
    assert r.status_code == 401 and "Wrong user name or password." in r.text


def test_auth_off():
    c = client(Settings())
    assert c.get("/").json() == {"user": None, "role": None}
    assert c.post(STOP).status_code == 202
    assert c.get("/login").status_code == 404


def test_api_keys_over_http(secret_dir, monkeypatch, caplog):
    monkeypatch.setenv("CI_KEY", "kp_" + "c" * 40)
    monkeypatch.setenv("RO_KEY", "kp_" + "r" * 40)
    keys = [ApiKey("ci", "admin", key_env="CI_KEY"), ApiKey("homepage", key_env="RO_KEY")]
    c = client(_settings(secret_dir, api_keys=keys))
    assert c.post(STOP, headers={"X-API-Key": "kp_" + "c" * 40}).status_code == 202
    assert c.post(STOP, headers={"Authorization": "Bearer " + "kp_" + "c" * 40}).status_code == 202
    assert c.post(STOP, headers={"X-API-Key": "kp_" + "r" * 40}).status_code == 403
    with caplog.at_level(logging.WARNING):
        r = c.get("/api/apps", headers={"X-API-Key": "kp_" + "x" * 40})
    assert r.status_code == 401 and r.json() == {"detail": "invalid API key"}
    assert "refused: invalid API key" in caplog.text
