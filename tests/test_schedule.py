import asyncio
import itertools
import logging
import random
import time
from datetime import UTC, date, datetime, timedelta

import pytest

from kube_power import annotations as ann
from kube_power.actions import Actions
from kube_power.config import ScheduleRule, SchedulesSettings, Settings, _build, check_schedules, local_time
from kube_power.history import Entry
from kube_power.model import AppState
from kube_power.schedule import Scheduler, Timeline, covers, forecast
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
PARIS = "Europe/Paris"


def _paris(day, hour, minute=0):
    return datetime(2026, 12, day, hour - 1, minute, tzinfo=UTC)


def _due(r, after, until):
    return [e.at for e in Timeline([r], PARIS).between(after, until)]


def test_times_follow_the_time_zone():
    r = rule()
    assert _due(r, T23 - timedelta(minutes=1), T23) == [T23]
    assert _due(r, T23, T23 + timedelta(minutes=5)) == []
    assert _due(r, T23, T23 + timedelta(days=2)) == [T23 + timedelta(days=1), T23 + timedelta(days=2)]
    assert _due(rule(timezone="UTC"), T23 - timedelta(minutes=1), T23) == []


@pytest.mark.parametrize(("day", "utc"), [("2027-03-28", "2027-03-28T01:00"), ("2027-10-31", "2027-10-31T00:30")])
def test_a_time_changed_by_the_clock_runs_once(day, utc):
    start = datetime.fromisoformat(day).replace(tzinfo=UTC) - timedelta(hours=1)
    r, runs = rule(cron="30 2 * * *"), []
    for minute in range(0, 12 * 60):
        now = start + timedelta(minutes=minute)
        runs += [at.strftime("%Y-%m-%dT%H:%M") for at in _due(r, now - timedelta(minutes=1), now)]
    assert runs == [utc]


@pytest.mark.parametrize(("day", "hours"), [("2027-03-27", 11), ("2027-10-30", 13)])
def test_a_period_over_a_clock_change(day, hours):
    start = datetime.fromisoformat(f"{day}T20:00+02:00" if day > "2027-06" else f"{day}T20:00+01:00").astimezone(UTC)
    line = Timeline([rule(cron="0 20 * * *", until="0 8 * * *")], PARIS)
    first, end = line.between(start - timedelta(hours=1), start + timedelta(hours=20))
    assert (first.at, first.ending, end.at, end.ending) == (start, False, start + timedelta(hours=hours), True)
    assert line.active(line.rules[0], end.at - timedelta(minutes=1)) and not line.active(line.rules[0], end.at)


# --- periods that combine -------------------------------------------------------------------------
def night(name="night", start=20, end=8, action="stop", **kw):
    return rule(name, action, f"0 {start} * * *", until=f"0 {end} * * *", **kw)


def _changes(*rules, app=None, since=(22, 12), until=(23, 12)):
    """When the app changes, in Paris hours of the days after."""
    app = app or World([]).cache.get("k3s", "immich")
    changes = forecast(app, Timeline(list(rules), PARIS), _paris(*since), _paris(*until))
    return [((at - _paris(since[0], 1)).total_seconds() / 3600 + 1, on) for at, on in changes]


def test_periods_combine():
    assert _changes(night()) == [(20, False), (32, True)]
    # the periods that keep an app off add up
    assert _changes(night(), night("late", 22, 10)) == [(20, False), (34, True)]
    assert _changes(night("late", 22, 10), night()) == [(20, False), (34, True)]
    assert _changes(night(), night("inside", 22, 6)) == [(20, False), (32, True)]
    # one that ends as another starts leaves no gap
    assert _changes(night(), night("day", 8, 11)) == [(20, False), (35, True)]
    # a period that is paused, or of another app, does not count
    assert _changes(night(), night("late", 22, 10, paused=True)) == [(20, False), (32, True)]
    assert _changes(night(), night("late", 22, 10, apps=["web"])) == [(20, False), (32, True)]


def test_off_wins_over_on():
    held_on = night("on", 18, 23, "start")
    # it says on until 23:00, so off after: the end of the night does not turn it on
    assert _changes(night(), held_on) == [(20, False)]
    assert Timeline([held_on, night()], PARIS).holding(World([]).cache.get("k3s", "immich"), _paris(22, 21)).name == "night"


def test_a_time_without_end_is_left_out_by_a_period():
    assert _changes(night(), rule("early", "start", "0 6 * * *")) == [(20, False), (32, True)]
    assert _changes(night("on", 18, 23, "start"), rule("evening", "stop", "0 20 * * *")) == [(23, False)]


def test_the_end_of_a_period_leaves_what_the_other_rules_say():
    # the only other rule stopped it before the period: it does not count
    assert _changes(night(), rule("noon", "stop", "0 15 * * *")) == [(15, False), (32, True)]
    # it stopped it during the period: it stays off
    assert _changes(night(), rule("late", "stop", "0 23 * * *")) == [(20, False)]
    # the others both stop and start it: their latest time counts, even before the period
    both = [rule("off", "stop", "0 19 * * *"), rule("on", "start", "0 9 * * *")]
    assert _changes(night(), *both) == [(19, False), (33, True)]


def test_an_end_without_a_start_is_not_a_time():
    r = rule(cron="0 20 * * FRI", until="0 8 * * *")
    events = Timeline([r], PARIS).between(_paris(22, 12), _paris(28, 12))
    assert [(e.at, e.ending, e.action) for e in events] == [(_paris(25, 20), False, "stop"), (_paris(26, 8), True, "start")]


def once(name="holidays", at="2026-12-22 20:00", until="2026-12-24 12:00", action="stop", **kw):
    return rule(name, action, "", at=at, until=until, **kw)


def test_a_date_wins_over_the_rules_that_repeat():
    # the morning start does not undo the holidays; the night that ended during them does not count
    assert _changes(night(), once(), until=(25, 12)) == [(20, False), (60, True), (68, False), (80, True)]
    # held on for one evening: not stopped at 20:00, but at its end, since the night still runs
    evening = once("party", "2026-12-22 19:00", "2026-12-22 23:00", "start")
    assert _changes(night(), evening) == [(23, False), (32, True)]
    # it is over at the end of the night, and says nothing more
    assert _changes(night(), once("party", "2026-12-22 21:00", "2026-12-22 23:00", "start")) == [
        (20, False),
        (21, True),
        (23, False),
        (32, True),
    ]
    # two dates that disagree: off wins
    assert _changes(once(until="2026-12-23 08:00"), evening) == [(20, False), (32, True)]


def test_the_end_of_the_holidays_during_a_night():
    assert _changes(once(until="2026-12-23 23:00"), night(), until=(24, 12)) == [(20, False), (56, True)]
    both = [rule("off", "stop", "0 20 * * *"), rule("on", "start", "0 8 * * *")]
    assert _changes(once(until="2026-12-23 23:00"), *both, until=(24, 12)) == [(20, False), (56, True)]


def test_a_date_without_end():
    assert _changes(once(until=""), until=(28, 12)) == [(20, False)]
    # during a night, it leaves the app off after it; before the night, it does not
    assert _changes(once(at="2026-12-22 23:00", until=""), night()) == [(20, False)]
    assert _changes(once(at="2026-12-22 15:00", until=""), night()) == [(15, False), (32, True)]


@pytest.mark.parametrize(
    ("by", "others", "start", "runs"),
    [
        ("schedule:holidays", [], (24, 12, 11), ["start"]),
        ("schedule:holidays", [], (28, 9), ["start"]),
        ("alex", [], (28, 9), []),  # someone turned it off since
        ("schedule:holidays", [night()], (27, 21), []),  # a night holds it now
        ("schedule:holidays", [night()], (27, 12), ["start"]),
        # the stop of 23:00 was missed too: it still says off
        ("schedule:holidays", [rule(), rule("on", "start", "0 7 * * *")], (27, 23, 30), []),
    ],
)
async def test_the_end_of_a_date_missed_while_down(by, others, start, runs):
    world = World([once(), *others], _with_state("off", by), start=_paris(*start))
    await world.tick()
    await world.tick(_paris(*start) + timedelta(minutes=1))
    assert [r[0] for r in world.runs.runs] == runs


def test_the_order_of_the_list_does_not_change_force():
    off = World([], _with_state("off", "alex")).cache.get("k3s", "immich")
    polite = night("polite", 22, 8, force=False)
    assert _changes(night(), polite, app=off) == _changes(polite, night(), app=off) == [(32, True)]


def test_an_end_that_could_be_every_minute_is_not_searched_for():
    line = Timeline([rule(cron="0 0 29 2 *", until="* * * * *")], PARIS)
    begun = time.perf_counter()
    events = list(itertools.islice(line.events(line.rules[0], T23), 8))
    assert [e.ending for e in events] == [False, True] * 4 and events[1].at - events[0].at == timedelta(minutes=1)
    assert time.perf_counter() - begun < 1


def test_starts_repeated_during_a_period():
    line = Timeline([rule(cron="0 20-22 * * *", until="0 8 * * *")], PARIS)
    events = line.between(_paris(22, 20, 30), _paris(23, 20))
    assert [(e.at, e.ending) for e in events] == [
        (_paris(22, 21), False),
        (_paris(22, 22), False),
        (_paris(23, 8), True),
        (_paris(23, 20), False),
    ]


def test_a_date_that_is_over_never_runs_again():
    r = once()
    line = Timeline([r], PARIS)
    assert not line.done(r, _paris(24, 11, 59)) and line.done(r, _paris(24, 12))
    assert line.between(_paris(24, 12), _paris(24, 12) + timedelta(days=800)) == []
    assert not line.done(rule(), _paris(24, 12))


async def test_a_restart_long_after_a_date():
    world = World([once()], start=_paris(24, 12, 11))
    await world.tick()
    await world.tick(_paris(28, 12))
    assert world.runs.runs == []


@pytest.mark.parametrize(
    ("time", "utc"),
    [
        ("2026-12-24 20:00", "2026-12-24T19:00"),
        (datetime(2026, 12, 24, 20), "2026-12-24T19:00"),  # YAML reads 2026-12-24 20:00:00 by itself
        ("2027-03-28 02:30", "2027-03-28T01:00"),  # does not exist: right after the change, as with cron
        ("2027-10-31 02:30", "2027-10-31T00:30"),  # exists twice: the first one
    ],
)
def test_dates_in_the_time_zone(time, utc):
    assert local_time(time, PARIS).strftime("%Y-%m-%dT%H:%M") == utc


async def test_a_period_stops_then_starts():
    world = World([night(), night("late", 22, 10)], start=_paris(22, 19))
    for day, hour in ((22, 20), (22, 22), (23, 8), (23, 10)):
        await world.tick(_paris(day, hour))
        app = world.cache.get("k3s", "immich")
        if world.runs.runs and world.runs.runs[-1][0] == ("stop" if app.state == AppState.ON else "start"):
            _follow(world)
    assert world.runs.runs == [("stop", "k3s", "immich", "schedule:night"), ("start", "k3s", "immich", "schedule:late")]


def _follow(world):
    """The cluster shows what the last action did."""
    action, cluster, name, user = world.runs.runs[-1]
    annotations = {ann.STATE: "off", ann.BY: user} if action == "stop" else {}
    world.sources[cluster].objects["Application"][0] = _app(name, name, annotations=annotations)
    world.cache.resync(cluster)


async def test_a_click_during_a_period_is_left_until_its_end():
    world = World([night(), rule("late", "stop", "0 23 * * *")], start=_paris(22, 20, 30))  # on: someone started it
    await world.tick(_paris(22, 21))
    assert world.runs.runs == []
    await world.tick(T23)  # a rule that agrees applies its state again
    assert world.runs.runs == [("stop", "k3s", "immich", "schedule:late")]


@pytest.mark.parametrize(("start", "runs"), [((22, 23), []), ((23, 8, 5), ["start"]), ((23, 8, 15), [])])
async def test_a_restart_during_a_period_or_after_its_end(start, runs):
    world = World([night()], _with_state("off", "schedule:night"), start=_paris(*start))
    await world.tick()
    assert [r[0] for r in world.runs.runs] == runs


@pytest.mark.parametrize(("by", "runs"), [("alex", []), ("schedule:night", ["start"])])
async def test_an_end_leaves_what_someone_stopped_with_force_false(by, runs):
    world = World([night(force=False)], _with_state("off", by), start=_paris(23, 7))
    await world.tick(_paris(23, 8))
    assert [r[0] for r in world.runs.runs] == runs


@pytest.mark.parametrize("seed", range(8))
async def test_the_forecast_says_what_the_loop_does(seed):
    pick, rules = random.Random(seed), []
    for i in range(4):
        start, end = pick.sample(range(24), 2)
        days = pick.choice(["*", "*", "MON-FRI", "WED"])
        until = pick.choice(["", f"0 {end} * * *"])
        rules.append(
            rule(f"r{i}", pick.choice(["stop", "start"]), f"0 {start} * * {days}", until=until, force=pick.random() < 0.7)
        )
    now = _paris(22, 12, 30)
    world = World(rules, start=now)
    expected = forecast(world.cache.get("k3s", "immich"), world.scheduler.timeline, now, now + timedelta(days=4))
    done = []
    for hour in range(4 * 24):
        at, before = _paris(22, 13) + timedelta(hours=hour), len(world.runs.runs)
        await world.tick(at)
        if len(world.runs.runs) > before:
            done.append((at, world.runs.runs[-1][0] == "start"))
            _follow(world)
    assert done == expected


def test_matches():
    cache = World([]).cache
    immich = cache.get("k3s", "immich")
    immich.category = "photos"
    assert covers(rule(apps=["imm*"]), immich) and not covers(rule(apps=["web"]), immich)
    assert covers(rule(apps=[], categories=["photos"]), immich) and not covers(rule(categories=["media"]), immich)
    assert covers(rule(clusters=["k*"]), immich) and not covers(rule(clusters=["lab"]), immich)


def test_forecast():
    now, week = T23 - timedelta(hours=1), T23 + timedelta(days=2)
    evening, morning = rule(), rule("morning", "start", "0 7 * * *")
    immich = World([]).cache.get("k3s", "immich")

    def seen(app, *rules):
        return [(at - T23, on) for at, on in forecast(app, Timeline(list(rules), PARIS), now, week)]

    hours = [(timedelta(hours=h), on) for h, on in ((0, False), (8, True), (24, False), (32, True), (48, False))]
    assert seen(immich, evening, morning) == hours
    assert seen(immich, rule(paused=True), morning) == []  # already on
    assert seen(immich, evening, rule("last", "start")) == []  # the last of the list
    off = World([], _with_state("off", "alex")).cache.get("k3s", "immich")
    assert seen(off, evening, morning) == hours[1:]
    polite = rule("morning", "start", "0 7 * * *", force=False)
    assert seen(off, polite) == [] and seen(immich, evening, polite) == hours


# --- settings -------------------------------------------------------------------------------------
def _schedules(*rules, **kw):
    return _build(Settings, {"schedules": {"rules": list(rules), **kw}}).schedules


GOOD = {"name": "night", "action": "stop", "cron": "0 23 * * MON-FRI", "apps": ["immich"]}


def test_settings():
    schedules = _schedules(GOOD, {**GOOD, "name": "first", "cron": "0 20 * * FRI#1", "timezone": "UTC", "until": "0 8 * * *"})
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
        ({"until": "0 25 * * *"}, "until .* crontab"),
        ({"until": "8:00"}, "until .* five fields"),
        ({"until": 8}, "until .* five fields"),
        ({"until": "0 23  * * MON-FRI"}, "never end"),
        ({"cron": ""}, "five fields"),
        ({"at": "2026-12-24 20:00"}, "not both"),
        ({"until": "2026-12-24 20:00"}, "until .* five fields"),
        ({"cron": "", "at": "2026-12-24"}, "a date and a time"),
        ({"cron": "", "at": "2026-12-24T20:00:00Z"}, "a date and a time"),
        ({"cron": "", "at": "2026-12-24 20:00+01:00"}, "a date and a time"),
        ({"cron": "", "at": "2026-02-30 20:00"}, "a date and a time"),
        ({"cron": "", "at": datetime(2026, 12, 24, 20, tzinfo=UTC)}, "a date and a time"),
        ({"cron": "", "at": date(2026, 12, 24)}, "a date and a time"),
        ({"cron": "", "at": "2026-12-24 20:00", "until": "0 8 * * *"}, "until .* a date and a time"),
        ({"cron": "", "at": "2026-12-24 20:00", "until": "2026-12-24 20:00"}, "not after"),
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
