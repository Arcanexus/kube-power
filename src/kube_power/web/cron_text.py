"""A crontab expression in plain words, in the language of the page: "Monday to Friday at 23:00". Only the usual
shapes: the others show their next runs and the expression itself."""

from __future__ import annotations

import re

from kube_power.web.i18n import t

DAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} {t('cron.and')} {words[-1]}"


def _day(value: str) -> int | None:
    if value.upper() in DAYS:
        return DAYS.index(value.upper())
    return int(value) % 7 if re.fullmatch("[0-7]", value) else None


def _weekdays(field: str) -> str | None:
    if match := re.fullmatch(r"(\w+?)(?:#([1-5])|(L))", field):
        day, nth = _day(match[1]), match[2] or "last"
        return None if day is None else t("cron.nth_day", nth=t(f"cron.nth.{nth}"), day=t(f"cron.day.{day}"))
    if match := re.fullmatch(r"(\w+)-(\w+)", field):
        first, last = _day(match[1]), _day(match[2])
        if first is None or last is None:
            return None
        return t("cron.range", first=t(f"cron.day.{first}"), last=t(f"cron.day.{last}"))
    days = [_day(d) for d in field.split(",")]
    return None if None in days else t("cron.days", days=_join([t(f"cron.day.{d}") for d in days]))


def describe(cron: str) -> str:
    """The expression in words, empty when it is not one of the usual shapes."""
    minute, hours, date, month, weekday = cron.split()
    if not minute.isdigit() or not re.fullmatch(r"\d+(,\d+)*", hours) or month != "*":
        return ""
    if date == "*":
        days = t("cron.daily") if weekday == "*" else _weekdays(weekday)
    elif weekday != "*":
        return ""
    elif date.upper() == "L":
        days = t("cron.last_day")
    else:
        days = t("cron.dates", dates=_join(date.split(","))) if re.fullmatch(r"\d+(,\d+)*", date) else None
    if not days:
        return ""
    text = t("cron.at", days=days, times=_join([f"{int(h):02}:{int(minute):02}" for h in hours.split(",")]))
    return text[0].upper() + text[1:]


def describe_until(cron: str) -> str:
    """The end of a period in words: "until 08:00", "until Monday at 08:00". Empty when it is not one of these shapes."""
    if not re.fullmatch(r"\d+ \d+ \* \* \S+", " ".join(cron.split())):
        return ""
    minute, hour, _, _, weekday = cron.split()
    time, day = f"{int(hour):02}:{int(minute):02}", _day(weekday)
    if weekday == "*":
        return t("cron.until", time=time)
    return "" if day is None else t("cron.until_day", day=t(f"cron.day.{day}"), time=time)
