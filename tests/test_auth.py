import asyncio
import base64
import logging
from unittest.mock import MagicMock

import pytest
from kubernetes import client

from kube_power import auth as auth_module
from kube_power.auth import Authenticator, User, ensure_secret, generate_secret, keep_auth_secret
from kube_power.config import ApiKey, AuthSettings, LocalUser, RoleSettings


def user(name: str, role: str, source: str = "local") -> User:
    return User(name, (role,), source, AuthSettings().permissions([role]))


@pytest.fixture
def secret_dir(tmp_path):
    (tmp_path / "admin.password").write_text("s3cret\n")
    (tmp_path / "session.key").write_text("k" * 40)
    return tmp_path


def test_authenticator(secret_dir, monkeypatch):
    (secret_dir / "bob").write_text("bobpw")
    monkeypatch.setenv("CAROL_PASSWORD", "carolpw")
    auth = Authenticator(
        AuthSettings(
            enabled=True,
            secret_dir=str(secret_dir),
            users=[
                LocalUser("bob", password_file=str(secret_dir / "bob")),
                LocalUser("carol", "admin", password_env="CAROL_PASSWORD"),
                LocalUser("dave", password_file=str(secret_dir / "missing")),
                LocalUser("erin"),
            ],
        )
    )
    assert auth.ready() and auth.enabled and auth.local_accounts
    assert auth.check_password("admin", "s3cret") == user("admin", "admin")
    assert auth.check_password("admin", "wrong") is None
    assert auth.check_password("bob", "bobpw") == user("bob", "readonly")
    assert auth.check_password("carol", "carolpw") == user("carol", "admin")
    assert auth.check_password("dave", "") is None and auth.check_password("erin", "") is None
    assert auth.check_password("nobody", "s3cret") is None

    cookie = auth.session(user("bob", "readonly"), now=1000)
    assert auth.from_session(cookie, now=1000) == user("bob", "readonly")
    assert auth.from_session(cookie, now=1000 + 24 * 3600 + 1) is None  # expired
    body, _, signature = cookie.partition(".")
    assert auth.from_session(f"{body}x.{signature}", now=1000) is None  # tampered
    assert auth.from_session("garbage", now=1000) is None
    assert auth.from_session(body + ".", now=1000) is None
    assert auth.unsign(auth.sign([1]) if False else auth.sign({"e": 0})) is None
    auth.settings.users[0].role = "admin"  # the role of now applies to the open sessions
    assert auth.from_session(cookie, now=1000) == user("bob", "admin")
    (secret_dir / "bob").write_text("newpw")  # a new password closes the sessions
    assert auth.from_session(cookie, now=1000) is None
    gone = auth.session(user("carol", "admin"), now=1000)
    auth.settings.users = auth.settings.users[:1]
    assert auth.from_session(gone, now=1000) is None

    basic = "Basic " + base64.b64encode(b"admin:s3cret").decode()
    assert auth.from_basic(basic) == user("admin", "admin")
    assert auth.from_basic("Bearer x") is None and auth.from_basic("Basic !!!") is None
    assert auth.anonymous is None
    auth.settings.anonymous_role = "readonly"
    assert auth.anonymous == user("anonymous", "readonly", "anonymous")


def test_user_properties():
    admin = user("a", "admin")
    readonly = user("r", "readonly")
    assert admin.admin and admin.can("power") and admin.role == "admin"
    assert not readonly.admin and not readonly.can("power")


def test_user_sees_patterns():
    settings = AuthSettings(roles={"edge": RoleSettings(["power"], ["lab", "edge-*"]), "all": RoleSettings(["power"])})
    auth = Authenticator(settings)
    edge = auth.user("bob", ["edge"])
    assert edge.sees("lab") and edge.sees("edge-1") and not edge.sees("k3s") and not edge.sees("lab2")
    assert auth.user("bob", ["all"]).sees("k3s")
    assert auth.user("bob", ["readonly"]).sees("anything")
    assert auth.user("bob", ["edge", "admin"]).sees("k3s")  # a role without clusters shows them all


def test_authenticator_without_secret(tmp_path):
    auth = Authenticator(AuthSettings(enabled=True, secret_dir=str(tmp_path)))
    assert not auth.ready() and auth.check_password("admin", "") is None
    auth.fallback = {"admin.password": "pw", "session.key": "key"}  # read from the API, until mounted
    assert auth.ready() and auth.check_password("admin", "pw") == user("admin", "admin")
    auth.settings.admin = False
    assert auth.check_password("admin", "pw") is None


def _secret(**data):
    return client.V1Secret(data={k: base64.b64encode(v.encode()).decode() for k, v in data.items()})


def test_ensure_secret(caplog):
    core = MagicMock()
    core.read_namespaced_secret.return_value = _secret(**{"admin.password": "a", "session.key": "k"})
    assert ensure_secret(core, "ns", "kube-power-auth") == {"admin.password": "a", "session.key": "k"}
    assert not core.create_namespaced_secret.called

    core = MagicMock()
    core.read_namespaced_secret.side_effect = client.ApiException(status=404)

    def create(namespace, body):
        assert namespace == "ns" and body.metadata.name == "kube-power-auth"
        assert body.metadata.labels == {"app.kubernetes.io/part-of": "kube-power"}
        assert len(body.string_data["admin.password"]) >= 20 and len(body.string_data["session.key"]) >= 60
        return _secret(**body.string_data)

    core.create_namespaced_secret.side_effect = create
    with caplog.at_level(logging.INFO):
        data = ensure_secret(core, "ns", "kube-power-auth")
    assert set(data) == set(generate_secret()) and "auth Secret ns/kube-power-auth created" in caplog.text

    core = MagicMock()  # created meanwhile by another pod
    core.read_namespaced_secret.side_effect = [client.ApiException(status=404), _secret(**{"admin.password": "b"})]
    core.create_namespaced_secret.side_effect = client.ApiException(status=409)
    assert ensure_secret(core, "ns", "kube-power-auth") == {"admin.password": "b"}
    assert "has no session.key key" in caplog.text

    core.read_namespaced_secret.side_effect = client.ApiException(status=403)
    with pytest.raises(client.ApiException):
        ensure_secret(core, "ns", "kube-power-auth")
    core.read_namespaced_secret.side_effect = client.ApiException(status=404)
    core.create_namespaced_secret.side_effect = client.ApiException(status=403)
    with pytest.raises(client.ApiException):
        ensure_secret(core, "ns", "kube-power-auth")


async def test_keep_auth_secret(monkeypatch, caplog, tmp_path):
    auth = Authenticator(AuthSettings(enabled=True, secret_dir=str(tmp_path)))
    await keep_auth_secret(None, "ns", auth)
    assert "the auth Secret is not created" in caplog.text
    monkeypatch.setattr(auth_module, "AUTH_SECRET_RETRY", 0)
    calls = []

    def ensure(core, namespace, name):
        calls.append((core, namespace, name))
        if len(calls) == 1:
            raise client.ApiException(status=403, reason="Forbidden")
        return {"session.key": "k"}

    monkeypatch.setattr(auth_module, "ensure_secret", ensure)
    await asyncio.wait_for(keep_auth_secret("core", "ns", auth), 5)
    assert calls == [("core", "ns", "kube-power-auth")] * 2 and auth.fallback == {"session.key": "k"}
    assert "cannot read or create the auth Secret ns/kube-power-auth: 403 Forbidden" in caplog.text


K = "kp_" + "h" * 40


def test_api_keys(secret_dir, monkeypatch, caplog):
    (secret_dir / "homepage.key").write_text(K + "\n")
    monkeypatch.setenv("CI_KEY", "kp_" + "c" * 40)
    monkeypatch.setenv("OLD_KEY", "kp_" + "o" * 40)
    keys = [
        ApiKey("homepage", key_file=str(secret_dir / "homepage.key")),
        ApiKey("ci", "admin", key_env="CI_KEY", expires="2999-12-31"),
        ApiKey("old", key_env="OLD_KEY", expires="2020-01-01"),
        ApiKey("unset", key_env="UNSET_KEY"),
        ApiKey("unreadable", key_file=str(secret_dir / "missing")),
    ]
    auth = Authenticator(AuthSettings(enabled=True, secret_dir=str(secret_dir), api_keys=keys))
    assert auth.from_api_key(K) == (user("homepage", "readonly", "apikey"), "")
    assert auth.from_api_key("kp_" + "c" * 40)[0].admin
    assert auth.from_api_key("kp_" + "x" * 40) == (None, "invalid API key")
    assert auth.from_api_key("kt_" + "h" * 40)[1].startswith("invalid API key: expected kp_ followed by 32 to 256")
    assert auth.from_api_key("kp_" + "o" * 40) == (None, "API key 'old' expired (expires: 2020-01-01)")
    assert [auth.api_key_state(k) for k in keys] == ["ok", "ok", "expired", "missing", "missing"]


def test_api_key_renewed_under_a_new_name(secret_dir, monkeypatch):
    monkeypatch.setenv("K", "kp_" + "s" * 40)
    keys = [ApiKey("old", key_env="K", expires="2020-01-01"), ApiKey("new", key_env="K")]
    found, refused = Authenticator(AuthSettings(enabled=True, secret_dir=str(secret_dir), api_keys=keys)).from_api_key(
        "kp_" + "s" * 40
    )
    assert found.name == "new" and found.source == "apikey" and not refused


def test_api_key_in_the_wrong_format_never_works(secret_dir, monkeypatch, caplog):
    monkeypatch.setenv("SHORT", "abc")
    monkeypatch.setenv("KT", "kt_" + "z" * 40)  # a kube-tower key is not a kube-power key
    keys = [ApiKey("short", key_env="SHORT"), ApiKey("kube-tower", key_env="KT")]
    auth = Authenticator(AuthSettings(enabled=True, secret_dir=str(secret_dir), api_keys=keys))
    assert auth.from_api_key("abc") == (None, "invalid API key: expected kp_ followed by 32 to 256 letters, digits, - or _")
    assert auth.from_api_key("kt_" + "z" * 40)[0] is None
    assert [auth.api_key_state(k) for k in keys] == ["format", "format"]
    assert caplog.text.count("API key 'short' refused: its value is not in the expected format") == 1
