import json
import logging
import sys

import pytest
from kubernetes.client import ApiException

from kube_power import logger
from kube_power.annotations import STATE
from kube_power.config import LogsSettings, Settings, check_logs
from kube_power.kubeops import explain
from kube_power.model import AppState
from kube_power.web import administration
from test_api import BOB, _bob, _client, _settings
from test_state import FakeSource, _application, _cache

ADMIN = ("admin", "s3cret")


def _record(message, level=logging.INFO, name="kube_power.web.login", exc=None, **fields):
    record = logging.LogRecord(name, level, "", 0, message, None, exc)
    vars(record).update(fields)
    return record


def _client_with_logs(settings):
    c, cache = _client(settings)
    logs = c.app.state.logs
    logs.handle(_record("kube-power started", name="kube_power.main"))
    logs.handle(_record("stop k3s/immich by <b>alex</b>", cluster="k3s", app="immich"))
    logs.handle(_record("cluster lab unreachable: no route", logging.WARNING, "kube_power.state", cluster="lab"))
    logs.handle(_record("details", logging.DEBUG))
    return c, logs


def test_parts_name_what_a_line_is_about():
    fields = {"cluster": "k3s", "app": "on", "user": "alex", "result": "off"}
    assert logger.parts("stop k3s/on by alex: off after 3 s", fields) == [
        ("stop ", ""), ("k3s/on", "app"), (" by ", ""), ("alex", "user"), (": ", ""), ("off", "off"), (" after 3 s", ""),
    ]  # fmt: skip
    assert logger.parts("lab-2 is not lab", {"cluster": "lab"}) == [("lab-2 is not ", ""), ("lab", "app")]
    assert logger.parts("nothing", {}) == [("nothing", "")]


def test_text_format_is_coloured(capsys):
    logger.setup("INFO", "text")
    log = logger.get("kube_power.web.login")
    log.info("start k3s/immich: on", extra={"cluster": "k3s", "app": "immich", "result": "on"})
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("broken")
    out, err = capsys.readouterr()
    assert "\033[94mINFO    \033[0m \033[90mlogin\033[0m start \033[1;96mk3s/immich\033[0m: \033[92mon\033[0m" in out
    assert "\033[91mERROR" in err and "ValueError: boom" in err


@pytest.mark.parametrize("name", logger.FORMATS)
def test_no_password_of_a_url_in_a_line(name):
    try:
        raise RuntimeError("401 for http://me:hunter2@prometheus:9090/api")
    except RuntimeError as exc:
        record = _record(f"unavailable: {exc}", exc=sys.exc_info())
    buffer = logger.LogBuffer()
    buffer.handle(record)
    line = logger.FORMATS[name]().format(record)
    assert "hunter2" not in line and "prometheus:9090" in line
    assert "hunter2" not in buffer.lines[0].message + buffer.lines[0].exc and "RuntimeError" in buffer.lines[0].exc


def test_the_buffer_keeps_the_last_lines():
    buffer = logger.LogBuffer(capacity=2)
    first = buffer.seq
    for i in range(3):
        buffer.handle(_record(f"line {i}"))
    assert [line.message for line in buffer.since()] == ["line 1", "line 2"]
    assert [line.message for line in buffer.since(first + 2)] == ["line 2"]
    assert buffer.lines[0].source == "login" and logger.short("urllib3.util") == "urllib3.util"
    buffer.handleError = lambda record: None
    buffer.emit(logging.LogRecord("x", 20, "", 0, "%d", ("a",), None))
    assert len(buffer.lines) == 2  # a line that cannot be written breaks nothing


def test_settings_of_the_logs():
    check_logs(Settings().logs)
    check_logs(LogsSettings("debug", "text"))
    with pytest.raises(ValueError, match="logs.level 'LOUD'"):
        check_logs(LogsSettings("LOUD"))
    with pytest.raises(ValueError, match="logs.format 'xml'"):
        check_logs(LogsSettings(format="xml"))


def test_logs_tab():
    c, logs = _client_with_logs(_settings())
    with c:
        page = c.get("/administration?tab=logs").text
        assert "Chercher dans les logs" in page and "data-log-pause" in page and "<option selected>INFO" in page
        assert "<option >DEBUG" not in page  # not written at this level
        assert '<b class="log-app">k3s/immich</b>' in page and "&lt;b&gt;alex&lt;/b&gt;" in page
        assert 'class="log log-warning"' in page and '<span class="log-source">state</span>' in page
        last = logs.lines[-1].seq
        assert c.get(f"/api/logs/lines?after={last}").text.strip() == ""
        logs.handle(_record("later"))
        fresh = c.get(f"/api/logs/lines?after={last}").text
        assert fresh.count('class="log ') == 1 and "later" in fresh and "<html" not in fresh


def test_logs_api():
    c, logs = _client_with_logs(_settings())
    with c:
        lines = c.get("/api/logs?level=info").json()
        assert [x["level"] for x in lines] == ["INFO", "INFO", "WARNING"]
        assert lines[1]["cluster"] == "k3s" and lines[1]["app"] == "immich" and "user" not in lines[1]
        assert [x["message"] for x in c.get(f"/api/logs?after={lines[-1]['seq']}").json()] == ["details"]
        assert c.get("/api/logs?level=loud").status_code == 422


def test_logs_need_their_permission(secret_dir, monkeypatch):
    c, _ = _client_with_logs(_bob(secret_dir, monkeypatch, ("settings",)))
    with c:
        assert c.get("/administration?tab=logs", auth=BOB).status_code == 403
        assert "tab=logs" not in c.get("/administration", auth=BOB).text
        assert c.get("/api/logs/lines", auth=BOB).status_code == 403
        assert "tab=logs" in c.get("/administration", auth=ADMIN).text


def test_logs_of_the_clusters_of_the_role(secret_dir, monkeypatch):
    c, _ = _client_with_logs(_bob(secret_dir, monkeypatch, ("logs",)))
    with c:
        assert 'href="administration?tab=logs"' in c.get("/cards", auth=BOB).text
        page = c.get("/administration?tab=logs", auth=BOB).text
        assert "no route" in page and "immich" not in page and "kube-power started" not in page
        assert "tab=settings" not in page
        assert [x["cluster"] for x in c.get("/api/logs", auth=BOB).json()] == ["lab"]
        assert "immich" not in c.get("/api/logs/lines", auth=BOB).text
        assert c.get("/administration", auth=BOB).status_code == 403
        assert "kube-power started" in c.get("/administration?tab=logs", auth=ADMIN).text


def test_every_tab_needs_a_permission():
    assert {administration.permission(t) for t in administration.TABS} == {"settings", "logs"}


def test_explain_a_refused_request():
    exc = ApiException(status=403, reason="Forbidden")
    assert explain(exc) == "403 Forbidden"
    exc.body, exc.headers = json.dumps({"message": "applications is forbidden"}), {"Audit-Id": "x"}
    assert explain(exc) == "403 Forbidden: applications is forbidden"
    assert explain(RuntimeError()) == "RuntimeError" and explain(RuntimeError("no")) == "no"


def test_a_cluster_says_once_that_it_is_down_and_back(caplog, monkeypatch):
    caplog.set_level(logging.INFO, "kube_power.state")
    clock = [1000.0]
    monkeypatch.setattr("kube_power.state.time.monotonic", lambda: clock[0])
    applications = [_application("a"), _application("b", annotations={STATE: "off"})]
    cache, _ = _cache({"k3s": FakeSource(applications)})
    cache.resync("k3s")
    cache.resync("k3s")
    assert caplog.messages == ["cluster k3s read: 2 application(s), 1 off, 0 without a switch"]
    caplog.clear()
    for _ in range(3):  # some requests refused, the others answered: not a line at each turn
        cache.mark_down("k3s", RuntimeError("no"))
        cache.mark_down("k3s", RuntimeError("still no"))
        cache.resync("k3s")
    assert caplog.messages == ["cluster k3s unreachable: no", "cluster k3s answers again"]
    caplog.clear()
    cache.mark_down("k3s", ApiException(status=401, reason="Unauthorized"))  # something else
    cache.resync("k3s")
    clock[0] += 3600
    cache.mark_down("k3s", ApiException(status=401, reason="Unauthorized"))
    assert [m for m in caplog.messages if "unreachable" in m] == ["cluster k3s unreachable: 401 Unauthorized"] * 2


def test_a_cluster_down_from_the_start_is_said(caplog):
    cache, _ = _cache({"k3s": FakeSource()})
    cache.mark_down("k3s", RuntimeError("no route"))
    assert "cluster k3s unreachable: no route" in caplog.text


def test_metrics_server_down_and_back(caplog):
    caplog.set_level(logging.INFO, "kube_power.state")
    cache, _ = _cache({"k3s": FakeSource()})
    cache._metrics_answer("k3s", "404")  # the cluster itself does not answer yet
    cache.resync("k3s")
    caplog.clear()
    for error in ("404", "404", "", ""):
        cache._metrics_answer("k3s", error)
    assert len(caplog.messages) == 2 and "unavailable" in caplog.messages[0] and "answers again" in caplog.messages[1]


def test_an_interrupted_action_is_said(caplog):
    cache, _ = _cache({"k3s": FakeSource([_application("a", annotations={STATE: "stopping"})])})
    cache.resync("k3s")
    assert cache.get("k3s", "a").state == AppState.INTERRUPTED
    assert caplog.text.count("k3s/a: the last action was interrupted") == 1
