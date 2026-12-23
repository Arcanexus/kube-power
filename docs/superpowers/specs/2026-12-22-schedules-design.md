# Scheduled stops and starts

Rules in the configuration turn apps off and on at given times. Asked by Alex on 2026-12-22.

## Goals

- Rules written like a crontab, extended with what a crontab cannot say: the first Friday of the month (`FRI#1`), the last day
  of the month (`L`), a time zone.
- Same safety as a click: protected apps, running jobs, saved replicas, history.
- See in the UI, in plain words, what a rule does, when it runs next and on which apps.

## Non-goals

- Editing the rules in the UI: they live in git, in the values of the chart. The UI shows them, read only.
- Stopping on inactivity, or waking an app up on a request.

## Approaches

| Approach | Verdict |
| --- | --- |
| **Rules in the chart values (chosen by Alex)** | Reviewed and versioned like the rest of the configuration; a change restarts kube-power (`checksum/config`). |
| Rules edited in the UI, kept in a ConfigMap | Immediate, but outside git, with a new permission to write. |
| Both | Two places to look at, more code. |

## A rule

`schedules.timezone` (Europe/Paris) and `schedules.rules[]`: `name`, `action` (`stop`, `start`), `cron` (five fields, read by
`cronsim`), `timezone` (optional), `apps`, `categories`, `clusters` (patterns; a value of each list given must match; at least one
list), `force`, `paused`. A mistake stops kube-power at startup, like every other setting.

## Behaviour

- A rule always runs, whatever was done before (changed by Alex on 2026-12-23; until 1.0.1 a start left what someone turned off by
  hand). With `force: false`, a start only turns on the apps **a rule** turned off (`power.arcanexus.com/by` starts with
  `schedule:`), and an app in error or interrupted is retried only if a rule put it there.
- Protected and unstoppable apps are skipped.
- A refused action (a running job, another action, a cluster that does not answer) is tried again for 30 minutes, then given up and
  written in the history as `skipped`, with the reason.
- After a restart, the times of the last 10 minutes are caught up, except for an app with an action in the history since then.
- When two rules touch the same app, the latest time wins; at the same minute, the last rule of the list.
- Nothing new is stored: the state is in the annotations and the history, as before. No new Kubernetes permission.
- Clock changes: a time that does not exist runs once, right after the change; a time that exists twice runs once.

## Parts

- `config.py`: `SchedulesSettings`, `ScheduleRule`, checks.
- `actions.py`: plan and run an action, moved out of the API so that a click and a rule go through the same code.
- `schedule.py`: which rules are due, on which apps, retries and catch-up; one loop in the process (one replica, `Recreate`).
- `web/`: the Schedules page (week, agenda and table views of the same rules, `planning.py`; asked by Alex on 2026-12-23), the next actions in the detail panel, `GET /api/schedules`, texts in English and French.
