"""Stops and starts at given times: the rules of `schedules` in the config.

Nothing is stored besides what every action already writes: the annotations of the Applications say that a rule
turned an app off (by: schedule:<rule>), the history says what was done since a time that is caught up after a
restart. One loop per process, and the chart never runs two of them (one replica, Recreate).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from zoneinfo import ZoneInfo

from cronsim import CronSim

from kube_power.actions import Actions
from kube_power.config import ScheduleRule, Settings
from kube_power.history import Entry, History
from kube_power.model import App, AppState
from kube_power.state import StateCache

log = logging.getLogger(__name__)
USER = "schedule:"  # followed by the name of the rule, where the name of a person would be
INTERVAL = 15.0  # seconds between two looks at the clock
RETRY_FOR = timedelta(minutes=30)  # a refused action is tried again this long after its time
CATCH_UP = timedelta(minutes=10)  # times missed by a restart that still run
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
    return covers(rule, app) and (app.switchable or (rule.action == "start" and app.state != AppState.ON))


def _times(rule: ScheduleRule, timezone: str, after: datetime):
    """The times of a rule after a date, in UTC. Clock changes are cronsim's: each time runs once."""
    for at in CronSim(rule.cron, after.astimezone(ZoneInfo(rule.timezone or timezone))):
        # in the hour a clock change repeats, cronsim gives the time of the first pass again
        if at.astimezone(UTC) > after:
            yield at.astimezone(UTC)


def upcoming(rule: ScheduleRule, timezone: str, now: datetime, count: int) -> list[datetime]:
    return [at for at, _ in zip(_times(rule, timezone, now), range(count), strict=False)]


def due(rule: ScheduleRule, timezone: str, after: datetime, until: datetime) -> datetime | None:
    """The latest time of the rule in (after, until]."""
    found = None
    for at in _times(rule, timezone, after):
        if at > until:
            break
        found = at
    return found


def forecast(app: App, rules: list[ScheduleRule], timezone: str, now: datetime, until: datetime) -> list[tuple[datetime, bool]]:
    """When the rules will turn the app on (True) or off (False), if nobody touches it and nothing refuses."""
    times: dict[datetime, ScheduleRule] = {}
    for rule in rules:
        if rule.paused or not acts_on(rule, app):
            continue
        for at in _times(rule, timezone, now):
            if at > until:
                break
            times[at] = rule  # at the same minute, the last rule of the list
    on = {AppState.ON: True, AppState.STARTING: True, AppState.OFF: False, AppState.STOPPING: False}.get(app.state)
    ours, changes = app.by.startswith(USER), []
    for at in sorted(times):
        rule = times[at]
        wanted = rule.action == "start"
        if on is wanted or not (rule.force or ours or (on and not wanted)):
            continue
        on, ours = wanted, True
        changes.append((at, wanted))
    return changes


@dataclass
class Job:
    """A rule whose time has come, on the clusters not looked at yet."""

    rule: ScheduleRule
    at: datetime
    clusters: set[str]


@dataclass
class Wanted:
    """What a rule wants for one app, until it is done, pointless or given up."""

    rule: ScheduleRule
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
        self.started = now()
        # without a history, nothing tells what was already done before the restart: no catch-up
        self.last = self.started - CATCH_UP if history is not None else self.started
        self.jobs: list[Job] = []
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
        schedules = self.settings.schedules
        for rule in schedules.rules:
            at = None if rule.paused else due(rule, schedules.timezone, self.last, now)
            if at is not None:
                log.info("schedule %s: %s, due at %s", rule.name, rule.action, stamp(at))
                self.jobs.append(Job(rule, at, set(self.cache.clusters())))
        self.last = max(self.last, now)
        self.jobs.sort(key=lambda j: j.at)  # stable: at the same minute, the order of the list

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
                    if covers(job.rule, app) and (key not in self.wanted or self.wanted[key].at <= job.at):
                        self.wanted[key] = Wanted(job.rule, job.at)
        for job in [j for j in self.jobs if now >= j.at + RETRY_FOR]:
            missed = [c for c in sorted(job.clusters) if not job.rule.clusters or _any(job.rule.clusters, c)]
            if missed:
                log.warning("schedule %s: given up on %s, which did not answer", job.rule.name, ", ".join(missed))
            job.clusters.clear()
        self.jobs = [j for j in self.jobs if j.clusters]

    async def _settle(self, key: tuple[str, str], want: Wanted) -> bool:
        """Act on the app if it still makes sense. False: not possible now, to try again."""
        app, action = self.cache.get(*key), want.rule.action
        if app is None:
            return True
        if app.state in (AppState.STOPPING, AppState.STARTING):  # an action that runs: see what it leaves
            want.reason = "another action was running"
            return False
        if not self._makes_sense(app, want.rule):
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
    def _makes_sense(app: App, rule: ScheduleRule) -> bool:
        """Always, unless the app is already as the rule wants it. With force: false, what someone did is left."""
        allowed = rule.force or app.by.startswith(USER)
        if rule.action == "stop":
            return app.switchable and (app.state == AppState.ON or (app.state != AppState.OFF and allowed))
        return app.state != AppState.ON and allowed

    async def _done_since(self, app: App, at: datetime) -> bool:
        """After a restart: the rule already ran, or someone acted on the app since."""
        entries = await asyncio.to_thread(self.history.list, app.cluster, app.name)
        return any(e.at >= stamp(at) and e.result != SKIPPED for e in entries)

    async def _give_up(self, key: tuple[str, str], want: Wanted) -> None:
        cluster, name = key
        log.warning("schedule %s: %s %s/%s given up: %s", want.rule.name, want.rule.action, cluster, name, want.reason)
        if self.history is None:
            return
        entry = Entry(stamp(self.now()), cluster, name, want.rule.action, USER + want.rule.name, SKIPPED, 0.0, want.reason)
        try:
            await asyncio.to_thread(self.history.add, entry)
        except Exception:  # noqa: BLE001
            log.warning("schedule %s: cannot write the history", want.rule.name, exc_info=True)
