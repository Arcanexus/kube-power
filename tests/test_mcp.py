import asyncio
import builtins
import json
import logging

import httpx
import pytest

from kube_power import annotations as ann
from kube_power.config import ApiKey, McpSettings, RoleSettings, Settings, check_mcp, load_settings
from test_api import FakeHistory, HoldExecutor, _app, _client, _settings, _sources
from test_config import _write

KEYS = {name: f"kp_{name}" + "x" * 40 for name in ("reader", "operator", "lab", "old")}
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
JSON = {"Accept": "application/json, text/event-stream"}


@pytest.fixture(autouse=True)
def _reset_executor():
    HoldExecutor.runs, HoldExecutor.gate = [], None
    yield
    HoldExecutor.runs, HoldExecutor.gate = [], None  # the gate belongs to the event loop of the test


@pytest.fixture
def settings(secret_dir, monkeypatch):
    for name, value in KEYS.items():
        monkeypatch.setenv(name.upper(), value)
    found = _settings(
        secret_dir,
        roles={"operator": RoleSettings(["power"]), "lab": RoleSettings(["power"], ["lab"])},
        api_keys=[
            ApiKey("reader", key_env="READER"),
            ApiKey("operator", "operator", key_env="OPERATOR"),
            ApiKey("lab", "lab", key_env="LAB"),
            ApiKey("old", key_env="OLD", expires="2020-01-01"),
        ],
    )
    found.mcp = McpSettings(enabled=True)
    return found


@pytest.fixture
def client(settings):
    c, _ = _client(settings, history=FakeHistory())
    with c:
        yield c


def message(method, params=None):
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}


def rpc(client, method, params=None, key="reader"):
    """A request of a client of 2025, without a session."""
    headers = JSON | {"X-API-Key": KEYS[key], "MCP-Protocol-Version": "2025-06-18"}
    answer = client.post("/mcp", headers=headers, json=message(method, params))
    assert answer.status_code == 200, answer.text
    return answer.json()["result"]


def names(client, key="reader"):
    return {t["name"] for t in rpc(client, "tools/list", key=key)["tools"]}


def call(client, tool, key="reader", **arguments):
    """(what the tool answered, whether it is an error)."""
    result = rpc(client, "tools/call", {"name": tool, "arguments": arguments}, key)
    (content,) = result["content"]
    return (content["text"], True) if result.get("isError") else (json.loads(content["text"]), False)


def without_empty(value):
    if isinstance(value, dict):
        return {k: without_empty(v) for k, v in value.items() if v not in ("", None)}
    return [without_empty(v) for v in value] if isinstance(value, list) else value


def test_off_by_default(settings):
    assert Settings().mcp.enabled is False
    settings.mcp.enabled = False
    c, _ = _client(settings)
    with c:
        assert c.post("/mcp", headers=JSON | {"X-API-Key": KEYS["operator"]}, json=message("ping")).status_code == 404


def test_needs_the_login(tmp_path):
    with pytest.raises(ValueError, match="mcp.enabled needs auth.enabled"):
        load_settings(_write(tmp_path, {"mcp": {"enabled": True}}))
    with pytest.raises(ValueError, match="mcp.enabled: expected true or false"):
        load_settings(_write(tmp_path, {"mcp": {"enabled": "yes"}, "auth": {"enabled": True}}))
    assert load_settings(_write(tmp_path, {"mcp": {"enabled": True}, "auth": {"enabled": True}})).mcp.enabled
    check_mcp(Settings())


def test_without_the_sdk(settings, monkeypatch):
    """The arm/v7 image has no SDK: kube-power says why it does not start."""
    real = builtins.__import__

    def no_sdk(name, *args, **kwargs):
        if name.startswith("mcp"):
            raise ModuleNotFoundError(f"No module named {name!r}", name="mcp")
        return real(name, *args, **kwargs)

    monkeypatch.delitem(__import__("sys").modules, "kube_power.web.mcp", raising=False)
    monkeypatch.setattr(builtins, "__import__", no_sdk)
    with pytest.raises(ValueError, match="mcp.enabled: .*arm/v7"):
        _client(settings)


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_only_an_api_key_opens_it(settings, method, path):
    settings.auth.anonymous_role = "readonly"
    c, _ = _client(settings)
    with c:

        def ask(**kwargs):
            return c.request(method, path, json=message("tools/list"), follow_redirects=False, **kwargs)

        assert ask().status_code == 401  # nor the anonymous role
        assert ask().json() == {"detail": "API key required: X-API-Key or Authorization: Bearer"}
        assert ask(auth=("admin", "s3cret")).status_code == 401
        assert ask(headers={"X-API-Key": "kp_" + "z" * 40}).json() == {"detail": "invalid API key"}
        assert "expired" in ask(headers={"X-API-Key": KEYS["old"]}).json()["detail"]
        assert c.post("/login", data={"username": "admin", "password": "s3cret"}, follow_redirects=False).status_code == 303
        assert c.get("/api/apps").status_code == 200  # the session works there
        assert ask().status_code == 401
        assert c.request(method, f"{path}?key={KEYS['operator']}", follow_redirects=False).status_code == 401


def test_a_page_of_another_site_cannot_call_it(client):
    headers = JSON | {"X-API-Key": KEYS["reader"], "Origin": "https://evil.example.com"}
    assert client.post("/mcp", headers=headers, json=message("tools/list")).status_code == 403


def test_clients_of_2025(client):
    hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    r = client.post("/mcp", headers=JSON | {"Authorization": f"Bearer {KEYS['reader']}"}, json=message("initialize", hello))
    assert r.status_code == 200 and "mcp-session-id" not in r.headers
    result = r.json()["result"]
    assert result["protocolVersion"] == "2025-06-18" and result["serverInfo"]["name"] == "kube-power"
    assert "turn" in result["instructions"].lower()
    assert "list_apps" in names(client)


def test_clients_of_2026(client):
    def ask(method, target=None, **params):
        headers = JSON | {"X-API-Key": KEYS["reader"], "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method}
        headers |= {"Mcp-Name": target} if target else {}
        r = client.post("/mcp", headers=headers, json=message(method, {**params, "_meta": META}))
        assert r.status_code == 200, r.text
        return r.json()["result"]

    assert "2026-07-28" in ask("server/discover")["supportedVersions"]
    listed = ask("tools/list")
    assert listed["cacheScope"] == "private"  # the list depends on the key
    assert "get_summary" in {t["name"] for t in listed["tools"]}
    result = ask("tools/call", "get_summary", name="get_summary", arguments={})
    assert json.loads(result["content"][0]["text"])["apps"] == 4


@pytest.mark.parametrize(
    ("tool", "arguments", "path"),
    [
        ("get_summary", {}, "/api/summary"),
        ("list_apps", {}, "/api/apps"),
        ("list_apps", {"cluster": "lab"}, "/api/apps?cluster=lab"),
        ("list_clusters", {}, "/api/clusters"),
        ("list_nodes", {"cluster": "k3s"}, "/api/clusters/k3s/nodes"),
        ("list_schedules", {}, "/api/schedules"),
        ("get_history", {}, "/api/history"),
        ("get_history", {"cluster": "k3s", "user": "alex"}, "/api/history?cluster=k3s&user=alex"),
    ],
)
def test_a_tool_says_what_the_api_says(client, tool, arguments, path):
    said, error = call(client, tool, **arguments)
    assert not error
    assert said == without_empty(client.get(path, headers={"X-API-Key": KEYS["reader"]}).json())


def test_list_apps_filters(client):
    def found(**arguments):
        return [a["name"] for a in call(client, "list_apps", **arguments)[0]]

    assert found(name="IMM") == ["immich"]
    assert found(state="off") == []
    assert found(state="on", cluster="k3s") == ["argocd", "immich", "n8n"]
    text, error = call(client, "list_apps", state="asleep")
    assert error and "interrupted" in text  # the states it could have asked for


def test_only_the_clusters_of_the_role(client):
    assert [a["cluster"] for a in call(client, "list_apps", "lab")[0]] == ["lab"]
    assert [c["name"] for c in call(client, "list_clusters", "lab")[0]] == ["lab"]
    assert [e["cluster"] for e in call(client, "get_history", "lab")[0]] == ["lab"]
    assert call(client, "list_nodes", "lab", cluster="k3s") == ("Error executing tool list_nodes: cluster k3s not visible", True)
    assert call(client, "list_nodes", cluster="nope") == ("Error executing tool list_nodes: unknown cluster nope", True)


async def test_two_callers_at_once(settings):
    """Each call sees its own user, also when they cross."""
    c, _ = _client(settings)
    app = c.app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:

            async def clusters(key):
                r = await http.post(
                    "/mcp",
                    headers=JSON | {"X-API-Key": KEYS[key]},
                    json=message("tools/call", {"name": "list_clusters", "arguments": {}}),
                )
                return [x["name"] for x in json.loads(r.json()["result"]["content"][0]["text"])]

            found = await asyncio.gather(*(clusters(k) for k in ["reader", "lab"] * 10))
    assert found == [["k3s", "lab"], ["lab"]] * 10


def test_tools_say_what_they_are(client):
    for tool in rpc(client, "tools/list", key="reader")["tools"]:
        assert tool["annotations"]["readOnlyHint"] is True and tool["annotations"]["openWorldHint"] is False, tool["name"]
        assert tool["description"] and tool["title"]


def test_the_key_is_never_logged(client, caplog):
    with caplog.at_level(logging.DEBUG):
        call(client, "list_apps")
    assert KEYS["reader"] not in caplog.text


ACTIONS = {"stop_app", "start_app"}


def test_actions_need_the_power_permission(client, caplog):
    assert "plan_action" in names(client) and not names(client) & ACTIONS
    assert names(client, "operator") >= ACTIONS
    with caplog.at_level(logging.WARNING):
        for tool in ACTIONS:
            text, error = call(client, tool, cluster="k3s", app="immich")
            assert error and text == f"permission power needed for {tool}"
    assert "reader (readonly) not allowed to call stop_app" in caplog.text
    assert HoldExecutor.runs == []


def test_actions_say_what_they_are(client):
    tools = {t["name"]: t["annotations"] for t in rpc(client, "tools/list", key="operator")["tools"]}
    assert tools["plan_action"]["readOnlyHint"] is True
    for name in ACTIONS:
        assert tools[name]["readOnlyHint"] is False and tools[name]["destructiveHint"] is (name == "stop_app")


def test_plan_action(client):
    plan, _ = call(client, "plan_action", cluster="k3s", app="immich")
    assert plan["action"] == "stop" and plan["blockers"] == [] and plan["losesData"] is False
    assert {"action": "scale", "target": "Deployment immich/immich", "value": 0} in plan["steps"]
    plan, _ = call(client, "plan_action", cluster="k3s", app="argocd")
    assert plan["steps"] == [] and "no switch" in plan["blockers"][0]
    assert call(client, "plan_action", cluster="k3s", app="nope")[1]
    assert HoldExecutor.runs == []


def test_stop_then_ask_again(client):
    assert call(client, "stop_app", "operator", cluster="k3s", app="immich") == ({"state": "stopping"}, False)
    (run,) = HoldExecutor.runs
    assert run[:2] == ("k3s", "immich") and run[3] == "operator"  # the name of the key, for the history
    text, error = call(client, "stop_app", "operator", cluster="k3s", app="immich")
    assert error and text.endswith("an action is already running")
    assert len(HoldExecutor.runs) == 1


def test_start(settings):
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app("immich", "immich", annotations={ann.STATE: "off", ann.BY: "alex"})
    c, _ = _client(settings, sources)
    with c:
        assert call(c, "plan_action", cluster="k3s", app="immich")[0]["action"] == "start"
        # already there: said, and nothing runs
        already = {"state": "off", "note": "already off, nothing to do"}
        assert call(c, "stop_app", "operator", cluster="k3s", app="immich") == (already, False)
        assert call(c, "start_app", "operator", cluster="lab", app="web")[0]["state"] == "on"
        assert HoldExecutor.runs == []
        assert call(c, "start_app", "operator", cluster="k3s", app="immich") == ({"state": "starting"}, False)
        assert len(HoldExecutor.runs) == 1


def test_a_refusal_gives_its_reason(settings):
    c, _ = _client(settings, _sources(job_running=True))
    with c:
        for app, reason in (("argocd", "no switch"), ("n8n", "1 job running"), ("nope", "unknown app nope on k3s")):
            text, error = call(c, "stop_app", "operator", cluster="k3s", app=app)
            assert error and reason in text
        text, error = call(c, "stop_app", "lab", cluster="k3s", app="immich")
        assert error and "not visible" in text
        assert HoldExecutor.runs == []


def test_an_app_that_loses_data_needs_a_confirmation(settings):
    settings.loses_data = ["imm*"]
    c, _ = _client(settings)
    with c:
        assert call(c, "plan_action", cluster="k3s", app="immich")[0]["losesData"] is True
        text, error = call(c, "stop_app", "operator", cluster="k3s", app="immich")
        assert error and "loses data" in text and "confirm_data_loss" in text and "ask" in text.lower()
        assert HoldExecutor.runs == []
        said, error = call(c, "stop_app", "operator", cluster="k3s", app="immich", confirm_data_loss=True)
        assert not error and said == {"state": "stopping"}
