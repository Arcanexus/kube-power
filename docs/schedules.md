# Schedules

Rules turn apps off and on at given times: the media apps every night, the lab on weekends. They are part of the
configuration, so they live in git with the values of the chart; the UI shows them, read only.

```yaml
config:
  schedules:
    timezone: Europe/Paris             # of every rule, unless it has its own
    rules:
      - name: media-night
        action: stop
        cron: "0 23 * * MON-FRI"       # between quotes
        until: "0 7 * * *"             # back on at 07:00
        categories: [media, photos]
      - name: holidays                 # once
        action: stop
        at: "2026-12-24 20:00"
        until: "2027-01-04 08:00"
        categories: [media, photos]
      - name: lab-first-friday
        action: stop
        cron: "0 20 * * FRI#1"
        timezone: UTC
        clusters: [lab]
        paused: true
```

A change restarts kube-power (the chart does it), and a mistake in a rule stops it at startup with a message that says which.

## A rule

| Key | Meaning |
| --- | --- |
| `name` | Its name, once: the history shows `schedule:<name>` where the name of a person would be |
| `action` | `stop` or `start` |
| `cron` | When, see below |
| `at` | Instead of `cron`: once, see [dates](#dates) |
| `until` | Optional: when it ends, in the same format as the start, `cron` or `at`. The next time after each start counts, see [periods](#periods) |
| `timezone` | Its time zone, else `schedules.timezone` |
| `apps`, `categories`, `clusters` | Which apps: names or patterns (`lab-*`). A value of **each list given** must match: `categories: [media]` with `clusters: [lab]` is the media apps of lab. At least one list; `apps: ["*"]` is every app |
| `force` | `true` by default: the rule always runs, whatever was done before. `false`: it leaves what someone did by hand, see below |
| `paused` | `true`: the rule stays in the list and does nothing |

## When

Five fields, like a crontab: minute, hour, day of the month, month, day of the week.

| Expression | When |
| --- | --- |
| `0 23 * * MON-FRI` | Monday to Friday at 23:00 |
| `30 7,19 * * *` | every day at 07:30 and 19:30 |
| `*/10 8-18 * * *` | every 10 minutes from 08:00 to 18:50 |
| `0 20 * * FRI#1` | the first Friday of the month at 20:00 |
| `0 20 * * 5L` | the last Friday of the month at 20:00 |
| `0 20 L * *` | the last day of the month at 20:00 |

Shortcuts such as `@daily` and a field for the seconds are not supported. When the clocks change, a time that does not exist
runs right after the change, and a time that exists twice runs once.

## What a rule does

A rule goes through the same steps and the same checks as a click ([how apps are turned off and on](recipes.md)).

- **It always runs, whatever was done before**: a stop turns off every app of the rule, a start turns them all on, also those
  someone turned off by hand, or left in error or interrupted. An app already in the right state is left as it is.
- **With `force: false`**, the rule leaves what someone did by hand: a start only turns on the apps *a rule* turned off, and an app
  in error or interrupted after what someone did is left to them.
- Protected apps, and apps without a switch, are never touched, even by `apps: ["*"]`.
- **Refused for now** (a job runs, another action runs, the cluster does not answer): tried again for 30 minutes, then given up. The
  history then says "skipped", with the reason, and a [notification](notifications.md) tells you. An action that starts and fails is not tried again: the app is in error.
- **kube-power was restarting at that time**: the times of the last 10 minutes are caught up, except for an app with an action in the
  history since then. This also holds for a rule added less than 10 minutes after its time. Older times are lost. The catch-up needs
  the history, so there is none when kube-power runs outside a cluster it manages (`clusters.inCluster: false`).
- **Two rules for one app**: they [combine](#rules-that-overlap) when at least one has an end. Between rules without `until`, the latest
  time wins; at the same minute, the last rule of the list.

## Periods

A rule without `until` is a moment: it stops or starts its apps, and says nothing of what comes after. With `until`, it is a period: its
apps are kept off (`action: stop`) or on (`action: start`) from each `cron` to the next `until`, then get the opposite. A `cron` and an
`until` every day are one night; `cron: "0 20 * * FRI"` with `until: "0 8 * * MON"` is the weekend.

"Kept" is for the other rules, not for people: a click works at any time, and stays until the next time of a rule. A period that had
already started more than 10 minutes before kube-power reads it does not act at once, but it counts from then on.

## Dates

`at` instead of `cron` makes a rule that runs once, with or without an end: `at: "2026-12-24 20:00"`, `until: "2027-01-04 08:00"`. The
times are in the `timezone` of the rule; an offset (`+01:00`, `Z`) or a day without a time is refused at startup.

If kube-power is down at the end, it turns the apps back on when it runs again, unless someone acted on them or another rule keeps them
off. **Do not remove a rule before its end**: nothing would turn its apps back on. Turn them on yourself, or move `until` closer.

Once its last time is over, the rule never runs again, also after a restart. kube-power does not write in git: the rule stays in the values
until you remove it, and does nothing there. The Schedules page moves it to a folded **Done** list, and the history keeps its actions.

## Rules that overlap

1. **The periods that keep an app off add up**: off as long as at least one says so, back at the end of the last one. 20:00 to 08:00 and
   22:00 to 10:00 give 20:00 to 10:00.
2. **A period of dates comes before the rules that repeat**: an app off for the holidays is not turned on by its morning rule, and one kept
   on for a weekend is not turned off by its night.
3. Between two periods of dates, or two that repeat, **off wins**.
4. **A rule without `until` is left out** when a period says the opposite at that time.
5. **At the end of the last period**, the app gets what its other rules say of that time. If they turn it both off and on, their latest time
   counts: a period that ends at 23:00 leaves the app off until the morning if its night started at 20:00. If they only do one of the two,
   their latest time counts if it came during the period. Else the app gets the opposite of the period.

`force` is the one of the rule that acts: an app someone turned off comes back at the end of the last period if that rule is forced, which is
the default. At the same minute, a forced rule goes first.

A rule that is `paused` does not count, nor does a rule for one date that is over.

## In the UI

The calendar icon opens the Schedules page. Three views of the same rules, the last one chosen is remembered by the browser:

- **Week**: one line per app, red when the rules keep it off, over the next 7 days (3 on a phone), with its next action. It is a
  forecast, from the state of the app now: a click, or a stop given up because a job runs, changes it.
- **Agenda**: the next 8 runs, day by day, beside the rules. The end of a period is a run too, and the apps another rule keeps as they are
  are shown apart, with the name of that rule.
- **Table**: the rules alone: when it starts and ends in plain words, the next run, the apps they act on now, paused or `force: false`.

The rules for one date that are over are under the views, in the **Done** list.

The search (rule, app, cluster, category) and the filter (stops, starts, paused) apply to the three views. The days and the hours are
in the time zone of your browser; the text of a rule is in the time zone of the rule. The detail panel of an app shows its next
scheduled actions. Someone whose role is limited to some clusters only sees the rules that act on an app of those clusters.

![Schedules, week](images/schedules.png)

![Schedules, agenda](images/schedules-agenda.png)

![Schedules, table](images/schedules-table.png)

`GET /api/schedules` gives the same ([API](api.md)).
