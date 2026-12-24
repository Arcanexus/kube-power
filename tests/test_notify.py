import asyncio
import json
import logging

import httpx
import pytest

from kube_power import logger
from kube_power.config import NotificationsSettings, NotificationTarget, Settings, _build, check_notifications
from kube_power.model import AppState
from kube_power.notify import Notifier, Problem, compose

SECRET = "s3cr3t"
FAILED = Problem(
    "failed", "2026-12-23T19:05:00Z", "in-cluster", "litellm", "stop", "schedule:litellm-night", "pods still running: litellm-0"
)
SKIPPED = Problem("skipped", "2026-12-23T19:30:00Z", "lab", "immich", "start", "schedule:morning", "1 job running")
UNREACHABLE = Problem("unreachable", "2026-12-23T19:30:00Z", "lab", "", "stop", "schedule:night")
LINK = "https://power.example.com/"


class Server:
    """The other end: what it gets, and what it answers (a status, a response or an exception) in turn."""

    def __init__(self, *answers):
        self.requests, self.answers = [], list(answers)

    def __call__(self, request):
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(answer)

    @property
    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


class Clock:
    def __init__(self):
        self.slept = []

    async def __call__(self, seconds):
        self.slept.append(seconds)


def _target(tmp_path, kind):
    (tmp_path / "token").write_text(SECRET + "\n")
    (tmp_path / "url").write_text(f"https://discord.test/api/webhooks/1/{SECRET}\n")
    url, token = str(tmp_path / "url"), str(tmp_path / "token")
    return {
        "ntfy": NotificationTarget("phone", "ntfy", url="https://ntfy.test/", topic="kp", token_file=token),
        "discord": NotificationTarget("chat", "discord", url_file=url),
        "telegram": NotificationTarget("family", "telegram", chat_id=-100123, token_file=token),
        "webhook": NotificationTarget("auto", "webhook", url="https://n8n.test/hook", token_file=token),
    }[kind]


def _notifier(server, *targets, language="en"):
    settings = NotificationsSettings(language=language, targets=list(targets))
    check_notifications(settings)
    return Notifier(settings, LINK, transport=httpx.MockTransport(server), sleep=Clock())


async def _run(notifier, *problems):
    for p in problems:
        notifier.add(p)
    task = asyncio.create_task(notifier.run())
    for _ in range(200):
        await asyncio.sleep(0)
        if notifier.status and not notifier._sending:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


TEXT = (
    "✗ litellm (in-cluster): stop failed, by the rule litellm-night\n  pods still running: litellm-0\n"
    "– immich (lab): start given up, by the rule morning\n  1 job running\n"
    "– lab did not answer: stop given up, by the rule night"
)


@pytest.mark.parametrize(
    ("kind", "url", "auth", "body"),
    [
        (
            "ntfy",
            "https://ntfy.test/",
            f"Bearer {SECRET}",
            {"topic": "kp", "title": "kube-power: 3 problems", "message": TEXT, "priority": 4, "click": LINK},
        ),
        (
            "discord",
            f"https://discord.test/api/webhooks/1/{SECRET}",
            None,
            {"content": f"kube-power: 3 problems\n{TEXT}\n{LINK}", "allowed_mentions": {"parse": []}},
        ),
        (
            "telegram",
            f"https://api.telegram.org/bot{SECRET}/sendMessage",
            None,
            {"chat_id": "-100123", "text": f"kube-power: 3 problems\n{TEXT}\n{LINK}"},
        ),
    ],
)
async def test_one_message_for_problems_close_together(tmp_path, kind, url, auth, body):
    server = Server()
    notifier = _notifier(server, _target(tmp_path, kind))
    await _run(notifier, FAILED, SKIPPED, UNREACHABLE)
    [request] = server.requests
    assert (request.method, str(request.url), request.headers.get("authorization")) == ("POST", url, auth)
    assert server.bodies == [body] and notifier.sleep.slept == [30]
    [status] = notifier.status.values()
    assert status["ok"] and status["error"] == ""


def _problem(kind, action="start"):
    return Problem(kind, "", "lab", "immich", action, "alex")


@pytest.mark.parametrize(
    ("priorities", "problems", "expected"),
    [
        ({}, [_problem("failed", "start")], 5),
        ({}, [_problem("failed", "stop")], 4),
        ({}, [_problem("unreachable")], 4),
        ({}, [_problem("skipped")], 3),
        ({}, [_problem("skipped"), _problem("failed", "start"), _problem("failed", "stop")], 5),
        ({"start": 2, "skipped": 1}, [_problem("failed", "start")], 2),
        ({"start": 2, "skipped": 1}, [_problem("skipped")], 1),
        ({"start": 2, "skipped": 1}, [_problem("failed", "start"), _problem("failed", "stop")], 4),
        (None, [_problem("skipped")], 3),
    ],
)
async def test_ntfy_priority_is_the_highest_of_the_problems(tmp_path, priorities, problems, expected):
    server = Server()
    target = _target(tmp_path, "ntfy")
    target.priorities = priorities
    await _run(_notifier(server, target), *problems)
    assert server.bodies[0]["priority"] == expected


@pytest.mark.parametrize(("priorities", "expected"), [({}, 3), ({"test": 1}, 1)])
async def test_ntfy_priority_of_the_test(tmp_path, priorities, expected):
    server = Server()
    target = _target(tmp_path, "ntfy")
    target.priorities = priorities
    await _notifier(server, target).test()
    assert server.bodies[0]["priority"] == expected


async def test_webhook_gets_the_events(tmp_path):
    server = Server()
    await _run(_notifier(server, _target(tmp_path, "webhook")), FAILED)
    [body] = server.bodies
    assert (
        body["title"] == "kube-power: 1 problem" and body["url"] == LINK and body["text"].startswith("kube-power: 1 problem\n✗")
    )
    assert body["events"] == [
        {
            "type": "failed",
            "at": "2026-12-23T19:05:00Z",
            "cluster": "in-cluster",
            "app": "litellm",
            "action": "stop",
            "user": "schedule:litellm-night",
            "reason": "pods still running: litellm-0",
        }
    ]
    assert server.requests[0].headers["authorization"] == f"Bearer {SECRET}"


def test_french_and_ten_lines_at_most():
    many = [Problem("failed", "", "lab", f"app-{i}", "start", "alex") for i in range(12)]
    message = compose(many, "fr", "", left_out=3)
    lines = message.body.split("\n")
    assert message.title == "kube-power : 15 problèmes" and len(lines) == 11
    assert lines[0] == "✗ app-0 (lab) : échec du démarrage, par alex" and lines[-1] == "et 5 de plus"


async def test_limits_and_text_of_others(tmp_path):
    bad = [Problem("failed", "", "lab", f"é{i}" * 200, "stop", "alex", "@everyone **é** [x](y)\n" * 400) for i in range(10)]
    server = Server()
    await _run(_notifier(server, *(_target(tmp_path, k) for k in ("ntfy", "discord", "telegram"))), *bad)
    ntfy, discord, telegram = server.bodies
    assert len(ntfy["message"].encode()) <= 4096 and len(ntfy["message"]) > 2000
    assert len(discord["content"]) == 2000 and discord["content"].endswith(f"…\n{LINK}")
    assert discord["allowed_mentions"] == {"parse": []}
    assert len(telegram["text"]) <= 4096 and telegram["text"].endswith(LINK) and "parse_mode" not in telegram


@pytest.mark.parametrize(
    ("answers", "slept", "ok"),
    [
        ((500, httpx.ConnectError("no"), 429, 200), [5, 30, 120], True),
        ((503, 503, 503, 503), [5, 30, 120], False),
        ((httpx.ReadTimeout("slow"), 204), [5], True),
        ((httpx.Response(429, headers={"Retry-After": "60"}), 200), [60], True),
        ((httpx.Response(429, headers={"Retry-After": "2"}), 200), [5], True),
        ((httpx.Response(429, headers={"Retry-After": "86400"}), 200), [300], True),
        ((httpx.Response(429, headers={"Retry-After": "Wed, 23 Dec 2026 20:00:00 GMT"}), 200), [5], True),
        ((httpx.Response(429, headers={"Retry-After": "nan"}), 200), [5], True),
        ((401,), [], False),
        ((httpx.Response(302, headers={"Location": "https://evil.test/"}),), [], False),
        ((RuntimeError("boom"),), [], False),
    ],
)
async def test_tries_again_when_it_can_help(tmp_path, answers, slept, ok):
    server = Server(*answers)
    notifier = _notifier(server, _target(tmp_path, "ntfy"))
    await _run(notifier, FAILED)
    assert notifier.sleep.slept == [30, *slept] and len(server.requests) == len(answers)
    assert notifier.status["phone"]["ok"] is ok


async def test_a_target_without_its_secret_does_not_stop_the_others(tmp_path, caplog):
    missing, empty = _target(tmp_path, "telegram"), _target(tmp_path, "discord")
    missing.token_file = str(tmp_path / "nothing")
    (tmp_path / "empty").write_text("\n")
    empty.url_file = str(tmp_path / "empty")
    server = Server()
    notifier = _notifier(server, missing, empty, _target(tmp_path, "ntfy"))
    await _run(notifier, FAILED)
    assert {k: v["ok"] for k, v in notifier.status.items()} == {"family": False, "chat": False, "phone": True}
    assert "notification family: not sent: the token is missing or empty" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        200,
        404,
        500,
        httpx.Response(302),
        httpx.ConnectError(f"no {SECRET}"),
        httpx.UnsupportedProtocol(SECRET),
        ValueError(SECRET),
    ],
)
async def test_no_secret_in_the_logs(tmp_path, answer, capsys):
    root = logging.getLogger()
    before, level = root.handlers[:], root.level
    try:
        logger.setup("DEBUG")
        notifier = _notifier(Server(*[answer] * 4), *(_target(tmp_path, k) for k in ("discord", "telegram")))
        notifier.settings.targets[0].name = "logs-discord"
        await _run(notifier, FAILED)
        result = await notifier.test()
    finally:
        root.handlers[:] = before
        root.setLevel(level)
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err + str(notifier.status) + str(result)


async def test_a_token_that_is_not_a_header(tmp_path):
    target = _target(tmp_path, "ntfy")
    (tmp_path / "token").write_text("clé\nautre")
    notifier = _notifier(Server(), target)
    [result] = await notifier.test()
    assert result == {"name": "phone", "type": "ntfy", "ok": False, "error": "the URL or the token is not valid"}


async def test_test_message(tmp_path):
    server = Server(200, 503)
    notifier = _notifier(server, _target(tmp_path, "ntfy"), _target(tmp_path, "webhook"), language="fr")
    first, second = await notifier.test()
    assert first == {"name": "phone", "type": "ntfy", "ok": True, "error": ""}
    assert second == {"name": "auto", "type": "webhook", "ok": False, "error": "HTTP 503"} and notifier.sleep.slept == []
    assert server.bodies[0]["title"] == "kube-power : test" and server.bodies[1]["events"] == []


async def test_nothing_is_kept_without_target_and_the_queue_is_bounded(tmp_path, monkeypatch):
    notifier = _notifier(Server())
    notifier.add(FAILED)
    assert notifier._waiting == []
    monkeypatch.setattr("kube_power.notify.WAITING", 2)
    server = Server()
    await _run(_notifier(server, _target(tmp_path, "webhook")), *[FAILED] * 5)
    assert server.bodies[0]["title"] == "kube-power: 5 problems" and len(server.bodies[0]["events"]) == 2


async def test_a_message_that_cannot_be_written_does_not_stop_the_loop(tmp_path, caplog):
    server = Server()
    notifier = _notifier(server, _target(tmp_path, "ntfy"))
    notifier.add(Problem("odd", "", "", "", "", ""))
    task = asyncio.create_task(notifier.run())
    for _ in range(10):
        await asyncio.sleep(0)
    assert "cannot write the message" in caplog.text and not task.done()
    task.cancel()


# --- settings -------------------------------------------------------------------------------------
NTFY = {"name": "phone", "type": "ntfy", "url": "https://ntfy.sh", "topic": "kp"}


def _check(*targets, **kw):
    check_notifications(_build(Settings, {"notifications": {"targets": list(targets), **kw}}).notifications)


def test_settings():
    _check(
        NTFY,
        {"name": "chat", "type": "discord", "urlFile": "/x/url"},
        {"name": "family", "type": "telegram", "chatId": -100123, "tokenFile": "/x/token"},
        {"name": "auto", "type": "webhook", "url": "https://n8n.test/hook"},
        language="fr",
    )


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ({**NTFY, "name": ""}, "a name"),
        ({**NTFY, "type": "slack"}, "expected one of ntfy, discord, telegram, webhook"),
        ({**NTFY, "topic": ""}, "ntfy needs topic"),
        ({**NTFY, "chatId": "1"}, "chatId is not for ntfy"),
        ({**NTFY, "url": "ntfy.sh/s3cr3t"}, r"url is not an http\(s\) URL"),
        ({"name": "c", "type": "discord", "url": "https://discord.test/s3cr3t"}, "discord needs urlFile"),
        ({"name": "t", "type": "telegram", "tokenFile": "/x"}, "telegram needs chatId"),
        ({"name": "w", "type": "webhook"}, "webhook needs url or urlFile"),
        ({"name": "w", "type": "webhook", "url": "https://x", "urlFile": "/x"}, "webhook needs url or urlFile"),
        ({**NTFY, "token": "s3cr3t"}, "unknown setting 'token'"),
        ({**NTFY, "priorities": {"failed": 5}}, "priorities, expected some of start, stop, unreachable, skipped, test"),
        ({**NTFY, "priorities": 5}, "priorities, expected some of start"),
        ({**NTFY, "priorities": {"start": 6}}, "priorities, expected numbers from 1"),
        ({**NTFY, "priorities": {"start": 0}}, "priorities, expected numbers from 1"),
        ({**NTFY, "priorities": {"start": "high"}}, "priorities, expected numbers from 1"),
        ({**NTFY, "priorities": {"start": True}}, "priorities, expected numbers from 1"),
        ({"name": "w", "type": "webhook", "url": "https://x", "priorities": {"start": 5}}, "priorities is not for webhook"),
    ],
)
def test_settings_refused(target, message):
    with pytest.raises(ValueError, match=message) as error:
        _check(target)
    assert SECRET not in str(error.value)


def test_settings_refuse_twice_the_same_name_and_an_unknown_language():
    with pytest.raises(ValueError, match="each name once"):
        _check(NTFY, NTFY)
    with pytest.raises(ValueError, match="language 'de', expected one of en, fr"):
        _check(NTFY, language="de")


# --- where the problems come from -----------------------------------------------------------------
async def test_a_failed_action_is_told():
    from test_schedule import World

    world, told = World([]), []
    world.actions.notify = told.append
    app = world.cache.get("k3s", "immich")

    class Executor:
        reason = "pods still running"

        def __init__(self, result):
            self.result = result

        async def run(self, *args):
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    for result in (AppState.OFF, AppState.ERROR, RuntimeError("no answer")):
        world.actions.executor = lambda ops, result=result: Executor(result)
        steps, _ = await world.actions.plan(app, "stop")
        assert world.actions.launch(app, "stop", steps, "alex")
        await asyncio.gather(*world.actions.tasks)
    assert [(p.type, p.cluster, p.app, p.action, p.user, p.reason) for p in told] == [
        ("failed", "k3s", "immich", "stop", "alex", "pods still running"),
        ("failed", "k3s", "immich", "stop", "alex", "no answer"),
    ]


async def test_what_a_rule_gives_up_is_told():
    from datetime import timedelta

    from test_api import _sources
    from test_schedule import T23, World, rule

    rules = [rule(apps=["n8n", "web"]), rule("lab", apps=["web"], clusters=["k3s"])]
    world, told = World(rules, _sources(job_running=True), list_clusters=("k3s",)), []
    world.actions.notify = told.append
    await world.tick(T23)
    await world.tick(T23 + timedelta(minutes=30))
    assert [(p.type, p.cluster, p.app, p.action, p.user) for p in told] == [
        ("unreachable", "lab", "", "stop", "schedule:night"),
        ("skipped", "k3s", "n8n", "stop", "schedule:night"),
    ]
    assert told[1].reason


@pytest.mark.parametrize(
    ("rules", "told"),
    [
        (["immich"], []),  # nothing of this rule on lab
        (["web"], [("unreachable", "lab", "stop", "schedule:night")]),
    ],
)
async def test_a_cluster_that_does_not_answer_is_only_told_for_what_was_to_do(rules, told, monkeypatch):
    from datetime import timedelta

    from test_schedule import T23, World, rule

    world, problems = World([rule(apps=rules)]), []
    world.actions.notify = problems.append
    reachable = world.cache.reachable
    monkeypatch.setattr(world.cache, "reachable", lambda c: (False, "down") if c == "lab" else reachable(c))
    await world.tick(T23)
    await world.tick(T23 + timedelta(minutes=30))
    assert [(p.type, p.cluster, p.action, p.user) for p in problems] == told
