"""Stops and starts at given times: the rules of `schedules` in the config.

Nothing is stored besides what every action already writes: the annotations of the Applications say that a rule
turned an app off (by: schedule:<rule>), the history says what was done since a time that is caught up after a
restart. One loop per process, and the chart never runs two of them (one replica, Recreate).
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from zoneinfo import ZoneInfo

from cronsim import CronSim

from kube_power.actions import Actions
from kube_power.config import ScheduleRule, Settings, local_time
from kube_power.history import Entry, History
from kube_power.model import App, AppState
from kube_power.notify import Problem
from kube_power.power import about
from kube_power.state import StateCache

log = logging.getLogger(__name__)
USER = "schedule:"  # followed by the name of the rule, where the name of a person would be
INTERVAL = 15.0  # seconds between two looks at the clock
RETRY_FOR = timedelta(minutes=30)  # a refused action is tried again this long after its time
CATCH_UP = timedelta(minutes=10)  # times missed by a restart that still run
MINUTE = timedelta(minutes=1)
MEMORY = 10_000  # past times kept, which cost more to find than the next ones
SKIPPED = "skipped"  # result, in the history, of an action given up


def stamp(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _any(patterns: list[str], value: str) -> bool:
    return any(fnmatchcase(value, p) for p in patterns)


def covers(rule: ScheduleRule, app: App) -> bool:
    """The app matches a value of each list the rule gives."""
    wanted = ((rule.apps, app.name), (rule.categories, app.category), (rule.clusters, app.cluster))
    return all(not patterns or _any(patterns, value) for patterns, value in wanted)


def acts_on(rule: ScheduleRule, app: App) -> bool:
    """The rule covers the app and may turn it off or on: not a protected one."""
    starts = rule.action == "start" or rule.until
    return covers(rule, app) and (app.switchable or (bool(starts) and app.state != AppState.ON))


OPPOSITE = {"stop": "start", "start": "stop"}


@dataclass(frozen=True)
class Event:
    """A time of a rule: its start, or the end of its period (`until`), which asks for the opposite."""

    at: datetime  # UTC
    rule: ScheduleRule
    ending: bool = False

    @property
    def action(self) -> str:
        return OPPOSITE[self.rule.action] if self.ending else self.rule.action


class Timeline:
    """The times of the rules, and what they want together for an app. Pure: the loop and the pages ask the same questions.

    A rule with `until` is a period, which holds its apps in its state. The periods combine: the ones that keep an app
    off add up, and the ones of a date (`at`) come before the ones that repeat. A rule without `until` is a moment."""

    def __init__(self, rules: list[ScheduleRule], timezone: str):
        self.rules, self.timezone = [r for r in rules if not r.paused], timezone
        self._known: dict[tuple, object] = {}

    # --- times ------------------------------------------------------------------------------------
    def _zone(self, rule: ScheduleRule) -> ZoneInfo:
        return ZoneInfo(rule.timezone or self.timezone)

    def _date(self, rule: ScheduleRule, ending: bool) -> datetime:
        return local_time(rule.until if ending else rule.at, rule.timezone or self.timezone)

    def done(self, rule: ScheduleRule, now: datetime) -> bool:
        """A rule for a date that is over: it never runs again."""
        return bool(rule.at) and self._date(rule, bool(rule.until)) <= now

    def _after(self, rule: ScheduleRule, ending: bool, after: datetime) -> Iterator[datetime]:
        """The starts or the ends of a rule after a time, in UTC. Clock changes are cronsim's: each time runs once."""
        if rule.at:
            if (at := self._date(rule, ending)) > after:
                yield at
            return
        for at in CronSim(rule.until if ending else rule.cron, after.astimezone(self._zone(rule))):
            # in the hour a clock change repeats, cronsim gives the time of the first pass again
            if at.astimezone(UTC) > after:
                yield at.astimezone(UTC)

    def _before(self, rule: ScheduleRule, ending: bool, at: datetime) -> datetime | None:
        """The last start or end of a rule at that time or before."""
        if rule.at:
            return date if (date := self._date(rule, ending)) <= at else None

        def find() -> datetime | None:
            # one minute later, since cronsim leaves out the time it is given; in UTC, a clock change moves nothing
            times = CronSim(rule.until if ending else rule.cron, (at + MINUTE).astimezone(self._zone(rule)), reverse=True)
            return next((t.astimezone(UTC) for t in times if t.astimezone(UTC) <= at), None)

        return self._memo(("before", rule.name, ending, at), find)

    def active(self, rule: ScheduleRule, at: datetime) -> bool:
        """The period of the rule runs at that time: from its start, included, to its end, excluded."""
        if not rule.until:
            return False
        start, end = self._before(rule, False, at), self._before(rule, True, at)
        return start is not None and (end is None or start >= end)

    def events(self, rule: ScheduleRule, after: datetime) -> Iterator[Event]:
        """The next times of a rule, in order. An `until` that ends nothing is not one, and is not looked for: every
        minute of a year may be one."""
        starts = (Event(at, rule) for at in self._after(rule, False, after))
        start, running, at = next(starts, None), self.active(rule, after), after
        while start or running:
            end = Event(next(self._after(rule, True, at)), rule, True) if running else None
            while start and (end is None or start.at < end.at):  # at the same minute, the end first
                yield start
                at, start = start.at, next(starts, None)
                if rule.until and end is None:
                    break
            running = bool(rule.until) and end is None
            if end:
                yield end
                at = end.at

    def _memo(self, key: tuple, find: Callable):
        """The pages ask the same for each app: a time of a rule is looked for once."""
        if key not in self._known:
            if len(self._known) > MEMORY:
                self._known.clear()
            self._known[key] = find()
        return self._known[key]

    def _within(self, rule: ScheduleRule, after: datetime, until: datetime) -> list[Event]:
        times = self.events(rule, after)
        return self._memo(("within", rule.name, after, until), lambda: list(itertools.takewhile(lambda e: e.at <= until, times)))

    def between(self, after: datetime, until: datetime, app: App | None = None) -> list[Event]:
        """The times of the rules (that act on an app) in (after, until]: in order, then in the order of the list."""
        rules = [r for r in self.rules if app is None or acts_on(r, app)]
        found = [e for r in rules for e in self._within(r, after, until)]
        return sorted(found, key=lambda e: e.at)

    # --- decisions --------------------------------------------------------------------------------
    def _covering(self, app: App) -> list[ScheduleRule]:
        return self._memo(("covering", app.cluster, app.name, app.category), lambda: [r for r in self.rules if covers(r, app)])

    def holding(self, app: App, at: datetime) -> ScheduleRule | None:
        """The period that decides of the app at that time: one of a date first, then off wins over on."""
        periods = [r for r in self._covering(app) if self.active(r, at)]
        periods = [r for r in periods if r.at] or periods
        return next(iter([r for r in periods if r.action == "stop"] or periods), None)

    def decide(self, app: App, events: list[Event]) -> tuple[ScheduleRule, str] | None:
        """What to do of an app at the time of these events (all at the same one), and for which rule. None: a period
        says otherwise."""
        # the answer only depends on the rules of the app: many apps often have the same
        names = tuple(r.name for r in self._covering(app))
        key = ("decide", names, tuple((e.rule.name, e.ending, e.at) for e in events))
        return self._memo(key, lambda: self._decide(app, events))

    def _decide(self, app: App, events: list[Event]) -> tuple[ScheduleRule, str] | None:
        held = self.holding(app, events[-1].at)
        last = events[-1]
        action = held.action if held else self._after_end(app, last, []) if last.ending else last.action
        # the last one, but one that always runs before one that leaves what someone did
        agree = sorted((e for e in events if e.action == action), key=lambda e: e.rule.force)
        if agree:
            return agree[-1].rule, action
        return None if held else (last.rule, action)

    def _after_end(self, app: App, end: Event, seen: list[ScheduleRule]) -> str:
        """What an app becomes at the end of the last period that held it: what the other rules say of that time. If
        they turn it both off and on, their latest time; else their latest time during the period; else the opposite
        of the period."""
        seen = [*seen, end.rule]
        # a period of a date is over, or it would hold the app: it says nothing more
        others = [r for r in self._covering(app) if r not in seen and not (r.at and r.until)]
        repeated = [r for r in others if not r.at]
        both = any(r.until for r in repeated) or len({r.action for r in repeated}) == 2
        start = self._period_start(end)
        latest = None
        for rule in others:
            since = None if both and not rule.at else start
            event = self._latest(rule, end.at)
            if event and (since is None or event.at >= since) and (latest is None or event.at >= latest.at):
                latest = event
        if latest is None:
            return end.action
        return self._after_end(app, latest, seen) if latest.ending else latest.action

    def _latest(self, rule: ScheduleRule, at: datetime) -> Event | None:
        """The last time of a rule at that time or before."""
        start = self._before(rule, False, at)
        if start is None or not rule.until:
            return start and Event(start, rule)
        end = self._memo(("end", rule.name, start), lambda: next(self._after(rule, True, start)))
        return Event(end, rule, True) if end <= at else Event(start, rule)

    def _period_start(self, end: Event) -> datetime:
        if end.rule.at:
            return self._date(end.rule, False)

        def find() -> datetime:
            previous = self._before(end.rule, True, end.at - MINUTE)
            if previous is None:
                return datetime.min.replace(tzinfo=UTC)
            return next(self._after(end.rule, False, previous - MINUTE))

        return self._memo(("start", end.rule.name, end.at), find)


def forecast(app: App, timeline: Timeline, now: datetime, until: datetime) -> list[tuple[datetime, bool]]:
    """When the rules will turn the app on (True) or off (False), if nobody touches it and nothing refuses."""
    on = {AppState.ON: True, AppState.STARTING: True, AppState.OFF: False, AppState.STOPPING: False}.get(app.state)
    ours, changes = app.by.startswith(USER), []
    for at, events in itertools.groupby(timeline.between(now, until, app), key=lambda e: e.at):
        decision = timeline.decide(app, list(events))
        if decision is None:
            continue
        rule, wanted = decision[0], decision[1] == "start"
        if on is wanted or not (rule.force or ours or (on and not wanted)):
            continue
        on, ours = wanted, True
        changes.append((at, wanted))
    return changes


@dataclass
class Job:
    """The rules whose time has come at the same minute, on the clusters not looked at yet."""

    at: datetime
    events: list[Event]
    clusters: set[str]
    # A period of a date whose end was missed: only the apps it turned off, and that nobody touched since.
    missed: bool = False


@dataclass
class Wanted:
    """What a rule wants for one app, until it is done, pointless or given up."""

    rule: ScheduleRule
    action: str
    at: datetime
    reason: str = ""


class Scheduler:
    def __init__(
        self,
        settings: Settings,
        cache: StateCache,
        actions: Actions,
        history: History | None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.settings, self.cache, self.actions, self.history, self.now = settings, cache, actions, history, now
        self.sleep = asyncio.sleep
        self.timeline = Timeline(settings.schedules.rules, settings.schedules.timezone)
        self.started = now()
        # without a history, nothing tells what was already done before the restart: no catch-up
        self.last = self.started - CATCH_UP if history is not None else self.started
        # A rule for one date has no next time to make up for an end missed while kube-power was down: without this, its
        # apps would stay off for ever. As if it ended now, so that the rules that repeat still have their say.
        over = [r for r in self.timeline.rules if r.action == "stop" and r.until and self.timeline.done(r, self.last)]
        clusters = set(cache.clusters())
        self.jobs = [Job(self.started, [Event(self.started, r, True)], set(clusters), missed=True) for r in over]
        self.wanted: dict[tuple[str, str], Wanted] = {}

    async def run(self) -> None:
        rules = self.settings.schedules.rules
        log.info("schedules: %d rule(s), %d paused", len(rules), sum(r.paused for r in rules))
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("schedules: this round failed, trying again")
            await self.sleep(INTERVAL)

    async def tick(self) -> None:
        now = self.now()
        self._collect(now)
        self._resolve(now)
        for key, want in list(self.wanted.items()):
            if await self._settle(key, want):
                self.wanted.pop(key, None)
            elif now >= want.at + RETRY_FOR:
                self.wanted.pop(key, None)
                await self._give_up(key, want)

    def _collect(self, now: datetime) -> None:
        """The rules whose time came since the last round."""
        for at, events in itertools.groupby(self.timeline.between(self.last, now), key=lambda e: e.at):
            events = list(events)
            for e in events:
                log.info("schedule %s: %s, due at %s", e.rule.name, "end" if e.ending else e.action, stamp(at))
            self.jobs.append(Job(at, events, set(self.cache.clusters())))
        self.last = max(self.last, now)

    def _resolve(self, now: datetime) -> None:
        """Find the apps of the rules, on the clusters that answer. The latest time wins; at the same minute, the
        last rule of the list."""
        for job in self.jobs:
            for cluster in sorted(job.clusters):
                if not self.cache.listed(cluster) or not self.cache.reachable(cluster)[0]:
                    continue
                job.clusters.discard(cluster)
                for app in self.cache.apps([cluster]):
                    key = (cluster, app.name)
                    events = [e for e in job.events if covers(e.rule, app)]
                    if job.missed and not (app.state == AppState.OFF and app.by == USER + job.events[0].rule.name):
                        continue
                    if not events or (key in self.wanted and self.wanted[key].at > job.at):
                        continue
                    if decision := self.timeline.decide(app, events):
                        self.wanted[key] = Wanted(*decision, job.at)
                    else:
                        held = self.timeline.holding(app, job.at).name
                        names = ", ".join(e.rule.name for e in events)
                        log.info("schedule %s: %s/%s left as it is, held by %s", names, cluster, app.name, held, extra=about(app))
        for job in [j for j in self.jobs if now >= j.at + RETRY_FOR]:
            for cluster in sorted(job.clusters):
                for name, action in self._not_done(job, cluster):
                    log.warning(
                        "schedule %s: %s given up on %s, which did not answer", name, action, cluster, extra={"cluster": cluster}
                    )
                    self.actions.notify(Problem("unreachable", stamp(now), cluster, "", action, USER + name))
            job.clusters.clear()
        self.jobs = [j for j in self.jobs if j.clusters]

    def _not_done(self, job: Job, cluster: str) -> list[tuple[str, str]]:
        """What the rules did not do on a cluster that did not answer: from its apps as last seen, or every rule that
        may be about it when it was never read. Nothing is said of a rule that had nothing to do there."""
        if not self.cache.listed(cluster):
            events = [e for e in job.events if not job.missed and (not e.rule.clusters or _any(e.rule.clusters, cluster))]
            return [(e.rule.name, e.action) for e in events]
        found = []
        for app in self.cache.apps([cluster]):
            events = [e for e in job.events if covers(e.rule, app)]
            if job.missed and app.by != USER + job.events[0].rule.name:
                continue
            if (decision := events and self.timeline.decide(app, events)) and self._makes_sense(app, *decision):
                found.append((decision[0].name, decision[1]))
        return list(dict.fromkeys(found))

    async def _settle(self, key: tuple[str, str], want: Wanted) -> bool:
        """Act on the app if it still makes sense. False: not possible now, to try again."""
        app, action = self.cache.get(*key), want.action
        if app is None:
            return True
        if app.state in (AppState.STOPPING, AppState.STARTING):  # an action that runs: see what it leaves
            want.reason = "another action was running"
            return False
        if not self._makes_sense(app, want.rule, action):
            return True
        if want.at <= self.started:
            try:
                if await self._done_since(app, want.at):
                    return True
            except Exception as exc:  # noqa: BLE001 - never undo what someone did meanwhile
                want.reason = f"cannot read the history: {exc}"
                return False
        if not self.cache.reachable(app.cluster)[0]:
            want.reason = "the cluster does not answer"
            return False
        steps, blocked = await self.actions.plan(app, action)
        if blocked:
            want.reason = "; ".join(blocked)
            return False
        return self.actions.launch(app, action, steps, USER + want.rule.name)

    @staticmethod
    def _makes_sense(app: App, rule: ScheduleRule, action: str) -> bool:
        """Always, unless the app is already as the rule wants it. With force: false, what someone did is left."""
        allowed = rule.force or app.by.startswith(USER)
        if action == "stop":
            return app.switchable and (app.state == AppState.ON or (app.state != AppState.OFF and allowed))
        return app.state != AppState.ON and allowed

    async def _done_since(self, app: App, at: datetime) -> bool:
        """After a restart: the rule already ran, or someone acted on the app since."""
        entries = await asyncio.to_thread(self.history.list, app.cluster, app.name)
        return any(e.at >= stamp(at) and e.result != SKIPPED for e in entries)

    async def _give_up(self, key: tuple[str, str], want: Wanted) -> None:
        cluster, name = key
        fields = {"cluster": cluster, "app": name}
        log.warning("schedule %s: %s %s/%s given up: %s", want.rule.name, want.action, cluster, name, want.reason, extra=fields)
        at, user = stamp(self.now()), USER + want.rule.name
        self.actions.notify(Problem("skipped", at, cluster, name, want.action, user, want.reason))
        if self.history is None:
            return
        entry = Entry(at, cluster, name, want.action, user, SKIPPED, 0.0, want.reason)
        try:
            await asyncio.to_thread(self.history.add, entry)
        except Exception:  # noqa: BLE001
            log.warning("schedule %s: cannot write the history", want.rule.name, exc_info=True)
