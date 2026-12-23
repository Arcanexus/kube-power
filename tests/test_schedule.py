import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest

from kube_power import annotations as ann
from kube_power.actions import Actions
from kube_power.config import ScheduleRule, SchedulesSettings, Settings, _build, check_schedules
from kube_power.history import Entry
from kube_power.model import AppState
from kube_power.schedule import Scheduler, covers, due, forecast, upcoming
from kube_power.state import EventHub, StateCache
from test_api import Cluster, Registry, _app, _settings, _sources

NIGHT = "0 23 * * *"
T23 = datetime(2026, 12, 22, 22, 0, tzinfo=UTC)  # 23:00 in Paris


def rule(name="night", action="stop", cron=NIGHT, apps=("immich",), **kw):
    return ScheduleRule(name=name, action=action, cron=cron, apps=list(apps), **kw)


class Runs:
    """An executor that writes the final annotations at once."""

    def __init__(self):
        self.runs = []

    def __call__(self, ops):
        return self

    async def run(self, app, steps, user, timeout, freed=None):
        stopping = steps[0].value == "stopping"
        self.runs.append(("stop" if stopping else "start", app.cluster, app.name, user))
        return AppState.OFF if stopping else AppState.ON


class MemoryHistory:
    def __init__(self, *entries):
        self.entries, self.fail = list(entries), False

    def list(self, cluster=None, app=None, user=None):
        if self.fail:
            raise RuntimeError("no answer")
        return [e for e in self.entries if cluster in (None, e.cluster) and app in (None, e.app)]

    def add(self, entry):
        if self.fail:
            raise RuntimeError("no answer")
        self.entries.insert(0, entry)


class World:
    def __init__(self, rules, sources=None, history=None, start=T23 - timedelta(hours=1), list_clusters=("k3s", "lab")):
        self.settings = _settings()
        self.settings.schedules = SchedulesSettings(rules=rules)
        self.sources = sources or _sources()
        clusters = [Cluster(n, f"https://{n}", "secret", None) for n in self.sources]
        self.cache = StateCache(
            Registry(clusters), self.settings, EventHub(), source_factory=lambda cluster, registry: self.sources[cluster.name]
        )
        self.cache.attach()
        for name in list_clusters:
            self.cache.resync(name)
        self.runs, self.history, self.now = Runs(), history if history is not None else MemoryHistory(), start
        self.actions = Actions(self.cache, self.settings, self.runs)
        self.scheduler = Scheduler(self.settings, self.cache, self.actions, self.history, now=lambda: self.now)

    async def tick(self, now=None):
        self.now = now or self.now
        await self.scheduler.tick()
        await asyncio.gather(*self.actions.tasks)


def _with_state(state, by, name="immich"):
    sources = _sources()
    sources["k3s"].objects["Application"][0] = _app(name, name, annotations={ann.STATE: state, ann.BY: by})
    return sources


# --- times ----------------------------------------------------------------------------------------
def test_due_and_upcoming_follow_the_time_zone():
    r = rule()
    assert due(r, "Europe/Paris", T23 - timedelta(minutes=1), T23) == T23
    assert due(r, "Europe/Paris", T23, T23 + timedelta(minutes=5)) is None
    assert due(r, "Europe/Paris", T23 - timedelta(days=3), T23 + timedelta(minutes=5)) == T23  # the latest only
    assert due(rule(timezone="UTC"), "Europe/Paris", T23 - timedelta(minutes=1), T23) is None
    assert upcoming(r, "Europe/Paris", T23, 2) == [T23 + timedelta(days=1), T23 + timedelta(days=2)]


@pytest.mark.parametrize(("day", "utc"), [("2027-03-28", "2027-03-28T01:00"), ("2027-10-31", "2027-10-31T00:30")])
def test_a_time_changed_by_the_clock_runs_once(day, utc):
    start = datetime.fromisoformat(day).replace(tzinfo=UTC) - timedelta(hours=1)
    r, runs = rule(cron="30 2 * * *"), []
    for minute in range(0, 12 * 60):
        now = start + timedelta(minutes=minute)
        if at := due(r, "Europe/Paris", now - timedelta(minutes=1), now):
            runs.append(at.strftime("%Y-%m-%dT%H:%M"))
    assert runs == [utc]


def test_matches():
    cache = World([]).cache
    immich = cache.get("k3s", "immich")
    immich.category = "photos"
    assert covers(rule(apps=["imm*"]), immich) and not covers(rule(apps=["web"]), immich)
    assert covers(rule(apps=[], categories=["photos"]), immich) and not covers(rule(categories=["media"]), immich)
    assert covers(rule(clusters=["k*"]), immich) and not covers(rule(clusters=["lab"]), immich)


def test_forecast():
    now, week = T23 - timedelta(hours=1), T23 + timedelta(days=2)
    night, morning = rule(), rule("morning", "start", "0 7 * * *")
    immich = World([]).cache.get("k3s", "immich")

    def seen(app, *rules):
        return [(at - T23, on) for at, on in forecast(app, list(rules), "Europe/Paris", now, week)]

    hours = [(timedelta(hours=h), on) for h, on in ((0, False), (8, True), (24, False), (32, True), (48, False))]
    assert seen(immich, night, morning) == hours
    assert seen(immich, rule(paused=True), morning) == []  # already on
    assert seen(immich, night, rule("last", "start")) == []  # the last of the list
    off = World([], _with_state("off", "alex")).cache.get("k3s", "immich")
    assert seen(off, night, morning) == hours[1:]
    polite = rule("morning", "start", "0 7 * * *", force=False)
    assert seen(off, polite) == [] and seen(immich, night, polite) == hours


# --- settings -------------------------------------------------------------------------------------
def _schedules(*rules, **kw):
    return _build(Settings, {"schedules": {"rules": list(rules), **kw}}).schedules


GOOD = {"name": "night", "action": "stop", "cron": "0 23 * * MON-FRI", "apps": ["immich"]}


def test_settings():
    schedules = _schedules(GOOD, {**GOOD, "name": "first", "cron": "0 20 * * FRI#1", "timezone": "UTC"})
    check_schedules(schedules)
    assert schedules.timezone == "Europe/Paris" and schedules.rules[1].timezone == "UTC"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"name": ""}, "name"),
        ({"action": "restart"}, "stop or start"),
        ({"cron": "0 25 * * *"}, "crontab"),
        ({"cron": "0 0 23 * * *"}, "five fields"),
        ({"cron": "0 0 30 2 *"}, "crontab"),
        ({"cron": 5}, "five fields"),
        ({"apps": []}, "apps, categories or clusters"),
        ({"apps": "immich"}, "list of names"),
        ({"timezone": "Europe/Pari"}, "time zone"),
        ({"force": "false"}, "true or false"),
        ({"paused": "no"}, "true or false"),
    ],
)
def test_settings_refused(change, message):
    with pytest.raises(ValueError, match=message):
        check_schedules(_schedules({**GOOD, **change}))


def test_settings_refuse_twice_the_same_name_and_a_bad_default_zone():
    with pytest.raises(ValueError, match="each name once"):
        check_schedules(_schedules(GOOD, GOOD))
    with pytest.raises(ValueError, match="schedules.timezone"):
        check_schedules(_schedules(timezone="../etc/passwd"))


# --- runs -----------------------------------------------------------------------------------------
async def test_stop_at_the_time_once():
    w = World([rule()])
    await w.tick(T23 - timedelta(seconds=10))
    assert w.runs.runs == []
    await w.tick(T23 + timedelta(seconds=5))
    await w.tick(T23 + timedelta(seconds=20))
    assert w.runs.runs == [("stop", "k3s", "immich", "schedule:night")]


async def test_paused_protected_and_off_apps_are_left():
    w = World([rule(paused=True), rule("protected", apps=["argocd"])])
    await w.tick(T23)
    assert w.runs.runs == [] and w.scheduler.wanted == {}
    w = World([rule()], _with_state("off", "alex"))
    await w.tick(T23)
    assert w.runs.runs == [] and w.scheduler.wanted == {}


@pytest.mark.parametrize(
    ("state", "by", "force", "runs"),
    [
        ("off", "schedule:night", False, 1),
        ("off", "alex", False, 0),
        ("off", "alex", True, 1),
        ("error", "schedule:night", False, 1),
        ("error", "alex", False, 0),
        ("stopping", "schedule:night", False, 1),  # interrupted by a restart
    ],
)
async def test_start_what_someone_stopped_unless_force_is_false(state, by, force, runs):
    w = World([rule("morning", "start", force=force)], _with_state(state, by))
    await w.tick(T23)
    assert len(w.runs.runs) == runs and w.scheduler.wanted == {}


def test_rules_are_forced_by_default():
    settings = _schedules(GOOD)
    check_schedules(settings)
    assert ScheduleRule().force and rule().force


async def test_start_leaves_an_app_that_is_on():
    w = World([rule("morning", "start")])
    await w.tick(T23)
    assert w.runs.runs == []


@pytest.mark.parametrize(
    ("state", "by", "force", "runs"),
    [
        ("error", "alex", True, 1),
        ("error", "alex", False, 0),
        ("error", "schedule:night", False, 1),
        ("starting", "alex", True, 1),  # interrupted by a restart
        ("starting", "alex", False, 0),
        ("off", "alex", True, 0),
    ],
)
async def test_stop_what_someone_left_in_error_unless_force_is_false(state, by, force, runs):
    w = World([rule(force=force)], _with_state(state, by))
    await w.tick(T23)
    assert len(w.runs.runs) == runs and w.scheduler.wanted == {}


async def test_a_running_job_delays_the_stop():
    sources = _sources(job_running=True)
    w = World([rule(apps=["n8n"])], sources)
    await w.tick(T23)
    assert w.runs.runs == []
    sources["k3s"].fake_ops.pods.clear()
    await w.tick(T23 + timedelta(minutes=12))
    assert w.runs.runs == [("stop", "k3s", "n8n", "schedule:night")]


async def test_given_up_after_30_minutes_with_the_reason_in_the_history(caplog):
    w = World([rule(apps=["n8n"])], _sources(job_running=True))
    await w.tick(T23)
    with caplog.at_level(logging.WARNING):
        await w.tick(T23 + timedelta(minutes=31))
        await w.tick(T23 + timedelta(minutes=32))
    assert w.runs.runs == [] and w.scheduler.wanted == {}
    [entry] = w.history.entries
    assert (entry.app, entry.action, entry.user, entry.result) == ("n8n", "stop", "schedule:night", "skipped")
    assert "job" in entry.reason and "n8n" in caplog.text


async def test_waits_for_the_action_of_someone():
    w = World([rule()])
    w.cache.running[("k3s", "immich")] = AppState.STARTING
    w.cache.rebuild("k3s")
    await w.tick(T23)
    assert w.runs.runs == []
    w.cache.running.clear()
    w.cache.rebuild("k3s")
    await w.tick(T23 + timedelta(minutes=1))
    assert len(w.runs.runs) == 1


async def test_waits_for_a_cluster_not_read_yet():
    w = World([rule(apps=["*"], clusters=["lab"])], list_clusters=("k3s",))
    await w.tick(T23)
    assert w.runs.runs == []
    w.cache.resync("lab")
    await w.tick(T23 + timedelta(minutes=2))
    assert w.runs.runs == [("stop", "lab", "web", "schedule:night")]


async def test_a_cluster_that_never_answers_is_given_up(caplog):
    w = World([rule(clusters=["lab"])], list_clusters=("k3s",))
    await w.tick(T23)
    await w.tick(T23 + timedelta(minutes=31))
    assert w.scheduler.jobs == [] and "lab" in caplog.text


async def test_the_latest_rule_wins():
    # same minute: the last of the list; a later time replaces a stop that still waits
    w = World([rule(), rule("keep", "start")])
    await w.tick(T23)
    assert w.runs.runs == []
    w = World([rule(apps=["n8n"]), rule("morning", "start", "10 23 * * *", ["n8n"])], _sources(job_running=True))
    await w.tick(T23)
    assert list(w.scheduler.wanted) == [("k3s", "n8n")]
    await w.tick(T23 + timedelta(minutes=10))
    assert w.runs.runs == [] and w.scheduler.wanted == {}


# --- restart --------------------------------------------------------------------------------------
async def test_catches_up_the_last_10_minutes():
    w = World([rule()], start=T23 + timedelta(minutes=8))
    await w.tick()
    assert len(w.runs.runs) == 1
    w = World([rule()], start=T23 + timedelta(minutes=11))
    await w.tick()
    assert w.runs.runs == []


async def test_no_catch_up_over_an_action_since():
    done = Entry("2026-12-22T22:00:05Z", "k3s", "immich", "stop", "schedule:night", "off", 20.0)
    w = World([rule()], history=MemoryHistory(done), start=T23 + timedelta(minutes=5))
    await w.tick()
    assert w.runs.runs == [] and w.scheduler.wanted == {}
    before = Entry("2026-12-22T21:00:00Z", "k3s", "immich", "start", "alex", "on", 20.0)
    w = World([rule()], history=MemoryHistory(before), start=T23 + timedelta(minutes=5))
    await w.tick()
    assert len(w.runs.runs) == 1


async def test_catch_up_waits_for_the_history():
    w = World([rule()], start=T23 + timedelta(minutes=5))
    w.history.fail = True
    await w.tick()
    assert w.runs.runs == [] and w.scheduler.wanted
    w.history.fail = False
    await w.tick(T23 + timedelta(minutes=6))
    assert len(w.runs.runs) == 1


async def test_no_catch_up_without_history():
    w = World([rule()], start=T23 + timedelta(minutes=5))
    w.scheduler = Scheduler(w.settings, w.cache, w.actions, None, now=lambda: w.now)
    await w.tick()
    assert w.runs.runs == []


async def test_the_loop_survives_an_error(caplog):
    w, ticks = World([rule()]), []

    async def tick():
        ticks.append(1)
        if len(ticks) == 1:
            raise RuntimeError("boom")

    async def sleep(seconds):
        if len(ticks) == 2:
            raise asyncio.CancelledError

    w.scheduler.tick, w.scheduler.sleep = tick, sleep
    with pytest.raises(asyncio.CancelledError):
        await w.scheduler.run()
    assert len(ticks) == 2 and "boom" in caplog.text


async def test_history_failure_does_not_stop_the_rules():
    w = World([rule(apps=["n8n"])], _sources(job_running=True))
    await w.tick(T23)
    w.history.fail = True
    await w.tick(T23 + timedelta(minutes=31))
    assert w.scheduler.wanted == {}


async def test_an_action_never_runs_twice():
    w = World([])
    app = w.cache.get("k3s", "immich")
    steps, _ = await w.actions.plan(app, "stop")
    assert w.actions.launch(app, "stop", steps, "alex") and not w.actions.launch(app, "stop", steps, "bob")
    await asyncio.gather(*w.actions.tasks)
    assert len(w.runs.runs) == 1
