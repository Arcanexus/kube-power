"""What the Schedules page shows: the week of each app, the next runs in order, and the rules."""

from __future__ import annotations

import itertools
from collections import Counter
from datetime import UTC, datetime, timedelta

from fastapi import Request

from kube_power.config import local_time
from kube_power.model import App, AppState
from kube_power.schedule import Event, Timeline, forecast, stamp
from kube_power.web import api
from kube_power.web.cron_text import describe, describe_until

WEEK = timedelta(days=7)
RUNS = 8  # shown in the agenda; as many are sent for each rule, so that a filter leaves a full list


def _search(rules: list[dict], apps: list[App]) -> str:
    words = [r["name"] for r in rules] + [w for a in apps for w in (a.name, a.cluster, a.category or "")]
    return " ".join(dict.fromkeys(w for w in words if w))


def _kinds(rule: dict) -> str:
    """For the filter: a period both turns off and on."""
    return "paused" if rule["paused"] else "stop start" if rule["until"] else rule["action"]


def _bars(changes: list[tuple[datetime, bool]], off: bool, now: datetime) -> list[dict]:
    """The times an app is off within the week, as a share of its width."""
    bars, since, until = [], now if off else None, now + WEEK
    for at, on in [*changes, (until, True)]:
        if not on:
            since = at
        elif since is not None:
            left, width = (since - now) / WEEK * 100, (at - since) / WEEK * 100
            bar = {"left": round(left, 3), "width": round(width, 3), "start": "", "end": ""}
            if since > now:
                bar["start"] = stamp(since)
            if at < until:
                bar["end"] = stamp(at)
            bars.append(bar)
            since = None
    return bars


def _week(request: Request, app: App, rules: list[dict], times: Timeline, now: datetime) -> dict:
    changes = forecast(app, times, now, now + WEEK)
    following = [("start" if on else "stop", stamp(at)) for at, on in changes[:1]]
    if not following:  # a rule that runs later than this week
        done = {AppState.ON: "start", AppState.OFF: "stop"}.get(app.state)  # what would change nothing is not an action
        coming = [(action, at) for at, _, action in api.planned(request, app) if at > stamp(now + WEEK)]
        following = [f for f in coming if f[0] != done][:1]
    return {
        "name": app.name,
        "cluster": app.cluster,
        "state": app.state.value,
        "bars": _bars(changes, app.state in (AppState.OFF, AppState.STOPPING), now),
        "next": {"action": following[0][0], "at": following[0][1]} if following else None,
        "paused": all(r["paused"] for r in rules),
        "kinds": " ".join(sorted({k for r in rules for k in r["kinds"].split()})),
        "search": _search(rules, [app]),
    }


def _run(rule: dict, event: Event, times: Timeline) -> dict:
    """A time of a rule in the agenda, and the apps that another rule keeps as they are."""
    left = [(a, held) for a in rule["apps"] if times.decide(a, [event]) is None and (held := times.holding(a, event.at))]
    kept = [a for a in rule["apps"] if a not in [app for app, _ in left]]
    # what an end leaves depends on the other rules of each app: the most common answer, all but always the only one
    actions = Counter(times.decide(a, [event])[1] for a in kept)
    return {
        "at": stamp(event.at),
        "rule": rule,
        "action": actions.most_common(1)[0][0] if actions else event.action,
        "ending": event.ending,
        "apps": kept,
        "left": [a for a, _ in left],
        "held_by": ", ".join(dict.fromkeys(held.name for _, held in left)),
    }


def view(request: Request, clusters: list[str], one_cluster: bool, now: datetime | None = None) -> dict:
    """With one cluster chosen: the rules that act on it, and what they do there."""
    now = (now or datetime.now(UTC)).replace(microsecond=0)
    default, rules, over, runs = request.app.state.settings.schedules.timezone, [], [], []
    times = api.timeline(request)
    for rule, apps in api.visible_rules(request):
        apps = [a for a in apps if a.cluster in clusters]
        if one_cluster and not apps:
            continue
        shown = {k: getattr(rule, k) for k in ("name", "action", "cron", "at", "until", "force", "paused")}
        events = [] if rule.paused else list(itertools.islice(times.events(rule, now), RUNS))
        shown |= {"rule": rule, "apps": apps, "next": stamp(events[0].at) if events else "", "timezone": rule.timezone or default}
        shown |= {
            "next_action": events[0].action if events else "",
            "text": "" if rule.at else describe(rule.cron),
            "until_text": "" if rule.at else describe_until(rule.until),
        }
        for key in ("at", "until") if rule.at else ():  # dates are shown in the time zone of the browser, like the runs
            shown[key] = stamp(local_time(shown[key], shown["timezone"])) if shown[key] else ""
        if times.done(rule, now):
            over.append(shown)
            continue
        shown |= {"kinds": _kinds(shown), "search": _search([shown], apps)}
        rules.append(shown)
        runs += [_run(shown, e, times) for e in events if apps]
    apps = {(a.cluster, a.name): a for r in rules for a in r["apps"]}
    return {
        "now": stamp(now),
        "rules": rules,
        "done": sorted(over, key=lambda r: r["until"] or r["at"], reverse=True),
        "runs": sorted(runs, key=lambda x: x["at"]),
        "shown_runs": RUNS,
        "counts": {k: sum(k in r["kinds"].split() for r in rules) for k in ("stop", "start", "paused")},
        "week": [_week(request, apps[k], [r for r in rules if apps[k] in r["apps"]], times, now) for k in sorted(apps)],
    }
