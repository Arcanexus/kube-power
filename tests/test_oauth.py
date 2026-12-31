import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import rsa

from kube_power.config import (
    ApiKey,
    McpOauthSettings,
    McpSettings,
    OidcSettings,
    RoleSettings,
    Settings,
    check_mcp,
    load_settings,
)
from kube_power.oidc import OidcError, OidcUnreachable
from kube_power.web.oauth import TokenChecker
from test_api import HoldExecutor, _client, _settings
from test_config import _write
from test_mcp import JSON, KEYS, message

UI, ISSUER = "https://idp.example.com/application/o/kube-power/", "https://idp.example.com/application/o/kube-power-mcp/"
DISCOVERY, JWKS, USERINFO = ISSUER + ".well-known/openid-configuration", ISSUER + "jwks/", "https://idp.example.com/userinfo/"
METADATA = {"issuer": ISSUER, "jwks_uri": JWKS, "userinfo_endpoint": USERINFO}
RESOURCE = "https://kp.example.com/mcp"
RSA = {kid: rsa.generate_private_key(public_exponent=65537, key_size=2048) for kid in ("one", "two", "forged")}


def jwks(*kids):
    keys = [json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(RSA[k].public_key())) for k in kids]
    return {"keys": [{**key, "kid": kid, "alg": "RS256", "use": "sig"} for key, kid in zip(keys, kids, strict=True)]}


def token(kid="one", key=None, headers=None, **claims):
    now = time.time()
    base = {"iss": ISSUER, "aud": "kube-power-mcp", "exp": now + 300, "iat": now, "sub": "u1", "preferred_username": "alex"}
    claims = {k: v for k, v in {**base, "groups": ["ops"], **claims}.items() if v is not None}
    return jwt.encode(claims, RSA[key or kid], algorithm="RS256", headers={"kid": kid, **(headers or {})})


@pytest.fixture(autouse=True)
def _reset_executor():
    HoldExecutor.runs, HoldExecutor.gate = [], None
    yield
    HoldExecutor.runs, HoldExecutor.gate = [], None


@pytest.fixture
def idp():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(DISCOVERY).respond(json=METADATA)
        mock.get(JWKS).respond(json=jwks("one"))
        yield mock


@pytest.fixture
def settings(secret_dir, monkeypatch):
    monkeypatch.setenv("READER", KEYS["reader"])
    oidc = OidcSettings(issuer=UI, client_id="ui", admin_groups=["ops"], role_groups={"lab": ["lab-people"]}, default_role="")
    found = _settings(
        secret_dir,
        url="https://kp.example.com/",
        roles={"lab": RoleSettings(["power"], ["lab"])},
        api_keys=[ApiKey("reader", key_env="READER")],
        oidc=oidc,
    )
    found.mcp = McpSettings(enabled=True, oauth=McpOauthSettings(enabled=True, issuer=ISSUER, client_id="kube-power-mcp"))
    check_mcp(found)
    return found


@pytest.fixture
def client(settings, idp):
    c, _ = _client(settings)
    with c:
        yield c


def ask(client, bearer, tool="get_summary", **arguments):
    params = {"name": tool, "arguments": arguments}
    return client.post("/mcp", headers=JSON | {"Authorization": f"Bearer {bearer}"}, json=message("tools/call", params))


def said(response):
    assert response.status_code == 200, response.text
    return response.json()["result"]["content"][0]["text"]


def tools(client, bearer):
    r = client.post("/mcp", headers=JSON | {"Authorization": f"Bearer {bearer}"}, json=message("tools/list"))
    return {t["name"] for t in r.json()["result"]["tools"]}


def test_discovery(client):
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        r = client.get(path)
        assert r.status_code == 200
        assert r.json() == {
            "resource": RESOURCE,
            "authorization_servers": [ISSUER],
            "scopes_supported": ["openid", "profile", "email", "groups"],
            "bearer_methods_supported": ["header"],
            "resource_name": "kube-power",
        }
    r = client.post("/mcp", headers=JSON, json=message("tools/list"))
    assert r.status_code == 401
    where = "https://kp.example.com/.well-known/oauth-protected-resource/mcp"
    assert r.headers["www-authenticate"] == f'Bearer resource_metadata="{where}", scope="openid profile email groups"'
    # what is not served is a 404, not the login page a client would try to read
    assert client.get("/.well-known/oauth-authorization-server", follow_redirects=False).status_code == 404


def test_off(settings, idp):
    settings.mcp.oauth.enabled = False
    c, _ = _client(settings)
    with c:
        assert c.get("/.well-known/oauth-protected-resource/mcp", follow_redirects=False).status_code == 404
        r = ask(c, token())
        assert r.status_code == 401 and "www-authenticate" not in r.headers


def test_a_login_only_reads_by_default(client):
    assert json.loads(said(ask(client, token())))["apps"] == 4
    assert not tools(client, token()) & {"stop_app", "start_app"}
    assert "permission power needed" in said(ask(client, token(), "stop_app", cluster="k3s", app="immich"))
    assert HoldExecutor.runs == []


def test_power(settings, idp):
    settings.mcp.oauth.power = True
    c, _ = _client(settings)
    with c:
        assert said(ask(c, token(), "stop_app", cluster="k3s", app="immich")) == '{"state":"stopping"}'
        assert HoldExecutor.runs[0][3] == "alex (MCP)"
        lab = token(groups=["lab-people"], preferred_username="bob")
        assert "not visible" in said(ask(c, lab, "stop_app", cluster="k3s", app="argocd"))
        assert [a["cluster"] for a in json.loads(said(ask(c, lab, "list_apps")))] == ["lab"]


def test_a_key_of_an_unknown_kind_does_not_hide_the_others(settings):
    c, _ = _client(settings)
    with c, respx.mock() as mock:
        mock.get(DISCOVERY).respond(json=METADATA)
        mock.get(JWKS).respond(json={"keys": [{"kty": "new", "kid": "x"}, *jwks("one")["keys"]]})
        assert ask(c, token()).status_code == 200


def test_power_never_adds_a_right(settings, idp):
    settings.mcp.oauth.power = True
    settings.auth.oidc.readonly_groups = ["readers"]
    c, _ = _client(settings)
    with c:
        assert "stop_app" not in tools(c, token(groups=["readers"]))


def _hs256_with_the_public_key():
    """The classic forgery: the public key of the provider used as the secret of a symmetric signature."""

    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=")

    claims = {"iss": ISSUER, "aud": "kube-power-mcp", "exp": time.time() + 300, "sub": "u1", "groups": ["ops"]}
    body = part({"alg": "HS256", "kid": "one"}) + b"." + part(claims)
    secret = json.dumps(jwks("one")["keys"][0]).encode()
    return (body + b"." + base64.urlsafe_b64encode(hmac.new(secret, body, hashlib.sha256).digest()).rstrip(b"=")).decode()


@pytest.mark.parametrize(
    "bad",
    [
        lambda: token(key="forged"),
        lambda: token(iss=UI),
        lambda: token(aud="ui"),
        lambda: token(aud=None),
        lambda: token(aud=["ui", "another"]),
        lambda: token(exp=time.time() - 120),
        lambda: token(exp=None),
        lambda: token(nbf=time.time() + 600),
        lambda: jwt.encode({"iss": ISSUER, "aud": "kube-power-mcp", "sub": "u1"}, "", algorithm="none"),
        _hs256_with_the_public_key,
        lambda: "not-a-token",
        lambda: "a.b.c",
    ],
)
def test_a_bad_token_is_refused(client, caplog, bad):
    bearer = bad()
    with caplog.at_level(logging.DEBUG):
        r = ask(client, bearer)
    assert r.status_code == 401, r.text
    assert 'error="invalid_token"' in r.headers["www-authenticate"] and "resource_metadata=" in r.headers["www-authenticate"]
    assert bearer not in caplog.text and bearer not in r.text


def test_someone_without_a_role(client, caplog):
    r = ask(client, token(groups=["others"]))
    # 403, not 401: a new login would not change it
    assert r.status_code == 403 and "alex (MCP) is in none of the groups" in r.json()["detail"]


def test_a_token_only_opens_mcp(client):
    headers = {"Authorization": f"Bearer {token()}"}
    assert client.get("/api/apps", headers=headers).status_code == 401
    assert client.post("/api/clusters/k3s/apps/immich/stop", headers=headers).status_code == 401


def test_api_keys_go_on_when_the_provider_is_down(settings):
    c, _ = _client(settings)
    with c, respx.mock() as mock:
        mock.get(DISCOVERY).mock(side_effect=httpx.ConnectError("down"))
        r = ask(c, token())
        assert r.status_code == 503 and "cannot reach the provider" in r.json()["detail"]
        assert ask(c, KEYS["reader"]).status_code == 200
        r = ask(c, "kp_" + "z" * 40)  # a wrong key does not start a login
        assert r.status_code == 401 and "www-authenticate" not in r.headers


@pytest.mark.parametrize(
    ("discovery", "keys"),
    [({"json": {**METADATA, "issuer": UI}}, {}), ({"text": "<html>"}, {}), ({}, {"status_code": 500}), ({}, {"json": []})],
)
def test_an_unusable_provider_is_not_a_bad_token(settings, discovery, keys):
    """503 and not 401, which would send the client to a login that cannot help."""
    c, _ = _client(settings)
    with c, respx.mock(assert_all_called=False) as mock:
        mock.get(DISCOVERY).respond(**(discovery or {"json": METADATA}))
        mock.get(JWKS).respond(**(keys or {"json": jwks("one")}))
        assert ask(c, token()).status_code == 503


def test_new_keys_of_the_provider(client, idp, monkeypatch):
    assert ask(client, token()).status_code == 200
    keys = idp.get(JWKS)
    keys.respond(json=jwks("one", "two"))
    read = keys.call_count
    assert ask(client, token("two")).status_code == 401  # just read: an unknown key does not make it ask again
    assert keys.call_count == read
    now = time.monotonic()
    monkeypatch.setattr("kube_power.web.oauth.time.monotonic", lambda: now + 61)
    assert ask(client, token("two")).status_code == 200
    assert ask(client, token("forged")).status_code == 401
    assert keys.call_count == read + 1


async def test_the_provider_is_asked_once_whatever_is_sent(settings):
    """Nobody logs in to send a token: junk must not make kube-power call the provider again and again."""
    checker = TokenChecker(settings.auth, settings.mcp.oauth)

    async def slow(_request):
        await asyncio.sleep(0.02)
        return httpx.Response(200, json=jwks("one"))

    with respx.mock() as mock:
        discovery, keys = mock.get(DISCOVERY).respond(json=METADATA), mock.get(JWKS).mock(side_effect=slow)
        found = await asyncio.gather(*(checker.user(token("forged")) for _ in range(20)), return_exceptions=True)
        assert {type(e) for e in found} == {OidcError}
        assert (discovery.call_count, keys.call_count) == (1, 1)


async def test_a_provider_that_fails_is_left_alone_for_a_while(settings, monkeypatch):
    checker, now = TokenChecker(settings.auth, settings.mcp.oauth), time.monotonic()
    with respx.mock(assert_all_called=False) as mock:
        discovery = mock.get(DISCOVERY).respond(500)
        mock.get(JWKS).respond(json=jwks("one"))
        for _ in range(5):
            with pytest.raises(OidcUnreachable):
                await checker.user(token())
        assert discovery.call_count == 1
        discovery.respond(json=METADATA)
        monkeypatch.setattr("kube_power.web.oauth.time.monotonic", lambda: now + 11)
        assert (await checker.user(token())).roles
        # down again when the keys are due: the ones it has still tell who is who
        discovery.respond(500)
        monkeypatch.setattr("kube_power.web.oauth.time.monotonic", lambda: now + 7200)
        assert (await checker.user(token())).roles


def test_a_token_the_provider_revoked(client, idp):
    idp.get(USERINFO).respond(401)
    r = ask(client, token(groups=None))
    assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]


def test_a_groups_claim_that_is_not_a_list(client):
    assert ask(client, token(groups=5)).status_code == 403
    assert ask(client, token(groups="ops")).status_code == 200


def test_groups_from_the_userinfo_endpoint(client, idp):
    info = idp.get(USERINFO).respond(json={"sub": "u1", "groups": ["ops"]})
    bearer = token(groups=None)
    assert ask(client, bearer).status_code == 200 and ask(client, bearer).status_code == 200
    assert info.call_count == 1  # asked once per token
    assert info.calls[0].request.headers["authorization"] == f"Bearer {bearer}"
    info.respond(json={"sub": "someone-else", "groups": ["ops"]})
    assert ask(client, token(groups=None, jti="2")).status_code == 403
    info.mock(side_effect=httpx.ConnectError("down"))
    assert ask(client, token(groups=None, jti="3")).status_code == 503


def test_settings(tmp_path):
    def load(oauth, **auth):
        auth = {"enabled": True, "url": "https://kp/", "oidc": {"issuer": UI, "clientId": "ui"}, **auth}
        return load_settings(_write(tmp_path, {"auth": auth, "mcp": {"enabled": True, "oauth": {"enabled": True, **oauth}}}))

    oauth = load({"clientId": "ai"}).mcp.oauth
    assert oauth.issuer == UI and oauth.power is False  # the provider of the login unless said otherwise
    assert load({"clientId": "ai", "issuer": ISSUER, "power": True}).mcp.oauth.issuer == ISSUER
    for bad, message_ in (
        ({}, "mcp.oauth.clientId is required"),
        ({"clientId": "ui"}, "a client of its own"),
        ({"clientId": "ai", "power": "yes"}, "mcp.oauth.power: expected true or false"),
        ({"clientId": "ai", "enabled": "false"}, "mcp.oauth.enabled: expected true or false"),
        ({"clientId": "ai", "issuer": "idp"}, "mcp.oauth.issuer: expected a URL"),
    ):
        with pytest.raises(ValueError, match=message_):
            load(bad)
    with pytest.raises(ValueError, match="needs auth.oidc.issuer"):
        load({"clientId": "ai"}, oidc={})
    with pytest.raises(ValueError, match="Dex of the chart"):
        load({"clientId": "ai"}, dexUrl="http://dex:5556")
    assert Settings().mcp.oauth.enabled is False
