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
        categories: [media, photos]
      - name: media-morning
        action: start
        cron: "0 7 * * MON-FRI"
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
  history then says "skipped", with the reason. An action that starts and fails is not tried again: the app is in error.
- **kube-power was restarting at that time**: the times of the last 10 minutes are caught up, except for an app with an action in the
  history since then. This also holds for a rule added less than 10 minutes after its time. Older times are lost. The catch-up needs
  the history, so there is none when kube-power runs outside a cluster it manages (`clusters.inCluster: false`).
- **Two rules for one app**: the latest time wins; at the same minute, the last rule of the list.

## In the UI

The calendar icon opens the rules: when in plain words, the next three runs (in the time zone of your browser) and the apps they act
on now. The detail panel of an app shows its next scheduled actions. Someone whose role is limited to some clusters only sees the rules
that act on an app of those clusters.

![Schedules](images/schedules.png)

`GET /api/schedules` gives the same ([API](api.md)).
