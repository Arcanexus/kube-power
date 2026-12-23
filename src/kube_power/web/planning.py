"""What the Schedules page shows: the week of each app, the next runs in order, and the rules."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import Request

from kube_power.model import App, AppState
from kube_power.schedule import forecast, stamp, upcoming
from kube_power.web import api
from kube_power.web.cron_text import describe

WEEK = timedelta(days=7)
RUNS = 8  # shown in the agenda; as many are sent for each rule, so that a filter leaves a full list


def _search(rules: list[dict], apps: list[App]) -> str:
    words = [r["name"] for r in rules] + [w for a in apps for w in (a.name, a.cluster, a.category or "")]
    return " ".join(dict.fromkeys(w for w in words if w))


def _kind(rule: dict) -> str:
    return "paused" if rule["paused"] else rule["action"]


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


def _week(request: Request, app: App, rules: list[dict], now: datetime) -> dict:
    schedules = request.app.state.settings.schedules
    changes = forecast(app, [r["rule"] for r in rules], schedules.timezone, now, now + WEEK)
    following = [("start" if on else "stop", stamp(at)) for at, on in changes[:1]]
    if not following:  # a rule that runs later than this week
        following = [(r.action, at) for at, r in api.planned(request, app) if at > stamp(now + WEEK)][:1]
    return {
        "name": app.name,
        "cluster": app.cluster,
        "state": app.state.value,
        "bars": _bars(changes, app.state in (AppState.OFF, AppState.STOPPING), now),
        "next": {"action": following[0][0], "at": following[0][1]} if following else None,
        "paused": all(r["paused"] for r in rules),
        "kinds": " ".join(sorted({_kind(r) for r in rules})),
        "search": _search(rules, [app]),
    }


def view(request: Request, clusters: list[str], one_cluster: bool, now: datetime | None = None) -> dict:
    """With one cluster chosen: the rules that act on it, and what they do there."""
    now = (now or datetime.now(UTC)).replace(microsecond=0)
    default, rules = request.app.state.settings.schedules.timezone, []
    for rule, apps in api.visible_rules(request):
        apps = [a for a in apps if a.cluster in clusters]
        if one_cluster and not apps:
            continue
        shown = {k: getattr(rule, k) for k in ("name", "action", "cron", "force", "paused")}
        times = [] if rule.paused else [stamp(at) for at in upcoming(rule, default, now, RUNS)]
        shown |= {"rule": rule, "apps": apps, "times": times, "timezone": rule.timezone or default, "text": describe(rule.cron)}
        shown |= {"kind": _kind(shown), "search": _search([shown], apps)}
        rules.append(shown)
    apps = {(a.cluster, a.name): a for r in rules for a in r["apps"]}
    runs = sorted(({"at": at, "rule": r} for r in rules if r["apps"] for at in r["times"]), key=lambda x: x["at"])
    return {
        "now": stamp(now),
        "rules": rules,
        "runs": runs,
        "shown_runs": RUNS,
        "counts": {k: sum(r["kind"] == k for r in rules) for k in ("stop", "start", "paused")},
        "week": [_week(request, apps[k], [r for r in rules if apps[k] in r["apps"]], now) for k in sorted(apps)],
    }
