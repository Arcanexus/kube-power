# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.3.0] - 2026-12-31

An MCP server, so that an AI such as Claude can look at the apps, and turn them off and on if you allow it ([MCP](docs/mcp.md)). It is off by
default: the configurations of 1.2 keep working without a change.

### Added

- **MCP server** on `/mcp` (`config.mcp.enabled`, off by default): an AI such as Claude reads the apps, clusters, nodes, schedules and
  history with an API key, and sees what the role of the key sees. With the `power` permission, it also turns apps off and on. Needs the login, and is not in the arm/v7 image.
- **OAuth 2 on `/mcp`** (`config.mcp.oauth`, off by default): an AI client logs the person in with the provider of `auth.oidc`, instead of
  an API key. The role comes from their groups, and these logins only read until `power` is true.
- The API tab of the **Administration** page shows the address of the MCP server and the command that adds it to Claude Code.

## [1.2.1] - 2026-12-28

Updated dependencies. Nothing to change in the configuration.

### Changed

- FastAPI 0.168.4, a bug fix release.
- The end-to-end tests of the CI create their cluster with kind-action 1.15.2.

## [1.2.0] - 2026-12-24

An Administration page with the configuration and the logs, a priority for each kind of notification, the SBOM with each release, and the fixes of
a security and an optimisation review. The configurations of 1.1.0 keep working without a change; kube-power can no longer be shown in an iframe.

### Added

- **Administration** page, in the user menu: the configuration in use with what differs from the defaults, also as YAML, every declared cluster
  and the state of the API keys. Read only, never a secret, for the roles with the `settings` permission
  ([Administration page](docs/ui-administration.md)).
- Its **Logs** tab: the last 2000 lines, live and in colour, with a search, a level and a pause, for the roles with the `logs` permission. Also
  `GET /api/logs`.
- `logs.format: text`: coloured lines for `kubectl logs`. The setting existed and did nothing; `json` stays the default. An unknown format or
  level now stops kube-power at startup.
- **Priorities** of the ntfy messages: 5 for a start that failed, 4 for a stop that failed or a cluster that did not answer, 3 for a rule that
  gave up and for the test; the highest one when a message has several problems. `priorities` changes them for each target, `ntfy.priorities`
  for the ntfy of the chart ([priorities](docs/notifications.md#priorities)).
- **SBOM**: each GitHub Release has the list of the packages of the image, `kube-power-vX.Y.Z.spdx.json` ([security](docs/security.md#sbom)).

### Changed

- The messages to ntfy were all of priority 4: see the priorities above.
- Lighter: the pods, the nodes and the workloads are read about fifteen times faster, and kept without the fields kube-power never uses; a
  change on a cluster is taken in about six times faster; the pages, scripts and styles are compressed.
- The logs say more of what matters: who asked for each stop and start and how long it took, a stop or a start refused or interrupted, the apps
  read on each cluster, a cluster, a Prometheus or a metrics-server that no longer answers and that is back, the notifications sent. And less of
  the rest: one line for an action that failed (a warning with the reason), one line per outage, the errors of Kubernetes without their headers,
  no line of the web server.

### Security

- The link of an app is only ever an `http(s)` address: Argo CD also takes the ones written in an annotation, and a `javascript:` address there
  could run with the session of whoever clicked on it.
- Password guessing: Basic auth was neither slowed down nor logged. It is now like the login page, and ten failures from an address make it wait
  5 minutes.
- `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options` and `Referrer-Policy` on every answer: no foreign script, no page of
  kube-power in a frame.
- A request to `/login` or `/api/dex/` bigger than 16 KiB or 1 MiB is refused: anyone could fill the memory of the pod before the login.
- `/api/docs` loads one version of Swagger UI, checked by its hash. `/redoc`, never documented, is gone.
- The workflows pin the actions of third parties to a commit, and the build of the image lost a permission it did not use.
- The user and the password written in a URL (the one of Prometheus) are masked in the logs.

## [1.1.0] - 2026-12-24

Notifications when something fails, and schedule rules that have an end, run once and combine. The configurations of 1.0.x keep working without a
change.

### Added

- `GET /api/summary`: the apps that are on, off and in error, and what the ones that are off free, in one call for a home dashboard, with an
  example for Homepage ([API](docs/api.md#home-dashboard)).
- `config.losesData`: the apps that keep data outside a volume. Their switch asks **Turn off and lose data?**, still in two clicks
  ([configuration](docs/configuration.md#apps-that-lose-data)). The detail panel of every app lists its `emptyDir` volumes, which a stop empties.
- Schedule rules can have an end, `until`: one rule says "off from 20:00 to 08:00", and **the rules that overlap combine**: the ones that
  keep an app off add up. The rules without `until` work as before ([schedules](docs/schedules.md#periods)). `GET /api/schedules` gives
  `until` and the next `runs`, ends included.
- Schedule rules for one date: `at: "2026-12-24 20:00"`, with or without `until`. They come before the rules that repeat, and once over they
  never run again and move to a **Done** list ([schedules](docs/schedules.md#dates)).
- **Notifications**: a message on ntfy, Discord, Telegram or a webhook when a stop or a start fails, or when a schedule rule gives up on an app or a
  cluster. `notifications.targets` in the values, the secrets in existing Secrets ([notifications](docs/notifications.md)). New metric
  `kube_power_notifications_total`. The About page shows the last result of each target and sends a test (`POST /api/notifications/test`).
- Optional **ntfy server in the chart** (`ntfy.enabled`, off by default): the notifications stay on your cluster, behind accounts kept in a Secret,
  and kube-power writes to it without anything in `notifications.targets`. `ntfy.retention` says how long it keeps the messages ([notifications](docs/notifications.md#ntfy-of-the-chart)).

### Security

- The logs no longer have the URL of the requests kube-power sends (Prometheus, OIDC provider): with the notifications, some are secrets.

## [1.0.2] - 2026-12-23

The Schedules page is easier to read, and **the default behavior of schedule rules changes**: read "Changed" before upgrading.

### Added

- Schedules page: three views to switch between, **Week** (when each app will be off), **Agenda** (the next runs, day by day) and
  **Table** (the rules), with colors and icons for stops and starts, a search and a filter ([schedules](docs/schedules.md#in-the-ui)).

### Changed

- **Schedule rules always run, whatever was done before**: a start also turns on the apps someone turned off by hand, and a stop or a
  start also takes the apps someone left in error or interrupted. **Before upgrading**, add `force: false` to the rules that must
  keep the old behavior; `force: true` is now the default and can be removed. `force: false` is accepted on a stop too
  ([schedules](docs/schedules.md#what-a-rule-does)).
- `force` and `paused` of a rule must be `true` or `false`: a text such as `"false"` is refused at startup.

## [1.0.1] - 2026-12-23

Fixes only. Nothing to change in the values, unless the ingress controller reaches kube-power from public addresses (see
`config.trustedProxies` below).

### Added

- `config.trustedProxies`: the addresses whose `X-Forwarded-Proto` and `X-Forwarded-For` are believed, the private networks
  by default ([configuration](docs/configuration.md#trusted-proxies)).

### Fixed

- `blockIfPods` and `operatorSelector` read `a!=b` as `a=b`: a stop could be allowed or refused wrongly. They now follow the
  label selectors of Kubernetes (`!=`, `in`, `notin`, `!key` too), and one that is not valid stops kube-power at startup.
- The pods of an app are counted again as soon as its stop or start ends, not up to 30 seconds later.
- When Argo CD does not keep the pause of auto-sync (before 3.1), the stop fails at once with the reason and turns nothing off;
  Argo CD used to start the app again.
- After a start that failed, kube-power no longer turns on an auto-sync that someone paused since.

### Security

- The forwarded headers were believed from any client, which could write any address in the login log.

## [1.0.0] - 2026-12-23

First stable version. kube-power turns Argo CD applications off and on, by hand or on a schedule, to free CPU and memory,
and never deletes anything: a switch per app, three views (Cards, Table, Nodes), several clusters, login, SSO and roles.

### Added

- Schedules: rules in the configuration (`config.schedules`) turn apps off and on at given times, with a crontab format extended with
  `FRI#1`, `5L`, `L` and time zones. A start only turns on what a rule turned off, unless `force`; a refused stop is tried again for
  30 minutes; a restart catches up the last 10 minutes. New Schedules page, next actions in the detail panel, `GET /api/schedules`.
- Nodes view: a gauge of the CPU used opens the row of each node; "CPU overload" and "memory overload" mark the nodes over 80 %.
- Nodes view: where an app that is off should fit follows its pods one by one (replicas saved at the stop), `nodeSelector`,
  node affinity, taints and tolerations, affinity between pods and the number of pods of a node, and says which rule keeps it
  away; a card shows its limits and its rules. A limit over the free memory is a warning.
- Nodes view: pointing at an app (or reaching it with the keyboard) shows its blocks on every node, its figures and the memory
  each node gains without it; for an app that is off, the nodes where it should fit, or what is missing.
- Nodes view: the bars show the memory really used on each node, by app, then by the system and the other pods, with a line
  for what is reserved; the overload marks follow the real use. Without a measure, the reserved memory as before, and it is said.
- What an app really used is saved when it is turned off: the Nodes view shows it as the memory the app takes back (else
  its 7-day peak, else its requests).
- The version at the bottom of every page, and an About page with the official links, the license, the components and
  what the instance runs.
- UI in English and in French: the browser's language, or the one chosen in the user menu; numbers, units and dates
  follow it. A new language is one file in `src/kube_power/web/locales/`.
- Nodes view: the apps that are off are listed under the nodes of their cluster with their switch, what they free and
  a bar at the scale of the largest node; the blocks show the state of their app; the memory free on each node; the bars
  are refreshed live.
- A search field in the three views that filters while typing (name, cluster, category, namespaces) and an
  All / On / Off filter with live counts and the memory freed; both are kept from one view to the other in the
  browser tab.
- An app that is off says what it frees, and its link is greyed; an app in error is filled in red.
- Everything lines up from one card or row to the next: fixed places and columns, cards of the same height.
- Phones and tablets: the table is a list on phones, hides its least useful columns on tablets, and the header no
  longer overflows at 768 px.
- The theme and the language are chosen directly in the user menu; "read only" is said once, above the apps.
- A red border on the card of an app that is off.
- Table view: the links to Argo CD and to the app come first in the actions, aligned from row to row.
- Project skeleton: package `kube_power`, JSON logs, tests pipeline (ruff, pytest, 90 % coverage
  threshold, coverage badge) and Dependabot for pip, Docker and GitHub Actions.
- Settings read from `/etc/kube-power/config.yaml` (`KUBE_POWER_CONFIG`), with kube-tower's formats:
  camelCase keys, durations such as `5m`, the same `clusters` and `auth` sections; plus `protected`,
  `operators` (operator recipes), `timeouts` and `historySize`.
- Cluster registry like kube-tower's (Secrets in the Argo CD format or with a `kubeconfig` key, Argo CD's
  own cluster Secrets), with where the Applications of each cluster live: its own Argo CD, or a central
  one on another registered cluster (`clusters.argocd.cluster`, Applications filtered by destination).
- Stop and start plans for simple apps (Deployments, StatefulSets to 0, CronJobs suspended) and
  operator-managed apps (operator first, then everything in its namespaces; databases first on start);
  protected apps (by name, or by a resource in Argo CD's namespace, kube-power's own or
  `protectedNamespaces`) and apps with a DaemonSet or an HPA get no switch, but one stopped before can still start; an operator recipe refuses a stop while
  a job runs (`blockIfPods`).
- Executor that runs these plans without deleting anything: auto-sync paused with
  `spec.syncPolicy.automated.enabled: false` (and only turned back on if kube-power paused it), the live
  replicas saved in `power.arcanexus.com/replicas` before scaling (never overwritten on a retry), states
  `stopping`, `off`, `starting`, `error` on the Application, start done when Healthy (and Synced only if the app
  was Synced at stop, `power.arcanexus.com/synced`), timeouts of 5 min (stop) and 10 min (start).
- Live state of the apps of every cluster: Applications, Deployments, StatefulSets and CronJobs watched
  (reopened with a backoff of 1 s to 30 s, an unreachable cluster shown without blocking the others), pods
  read every 30 s; state changes pushed to subscribers filtered by the clusters they may see; an app left
  in `stopping` or `starting` by a restart shows `interrupted`.
- Requests and limits of each app, current CPU from metrics-server and memory (RSS) from Prometheus (every
  15 s; metrics-server's memory for a cluster without a Prometheus), 7-day peaks from Prometheus (every 5 min, optional), pod and job counts, and node usage split by app; an app that is off
  shows the requests saved at stop.
- History of the actions in the `kube-power-history` ConfigMap (last 100, conflicts retried), one Event on
  the Application and one JSON log line per action.
- `deploy/remote-cluster-rbac.yaml` and `deploy/cluster-secret.example.yaml` to register a remote cluster.
- Login like kube-tower's, with kube-power's own names: built-in `admin` with a generated password in the
  Secret `kube-power-auth`, local accounts, OIDC (PKCE) and the optional Dex of the chart, API keys `kp_`
  with a role and an expiration, Basic auth, roles `readonly` and `admin` plus your own with permissions
  (`power`, `profiles`, `logs`, `settings`) and clusters; requests from another site refused.
- JSON API: apps, clusters, nodes, the plan of an action, stop and start (202, then in the background;
  409 for a protected or blocked app or an action already running; running jobs read live;
  a start waits until the workloads of the cluster are listed (their saved values), 403 for a cluster the role does not
  see), history, `/healthz`, `/readyz`, and live states over Server-Sent Events (`/api/events`, a ping
  every 15 s), all filtered by the clusters of the user's roles; each app links to its page in Argo CD.
  An app whose action runs shows `stopping` or `starting` at once, and an interrupted one says which
  action Retry replays. Docs: `docs/api.md`, `docs/authentication.md`, `docs/rbac.md`.
- Web UI without a framework: views Cards (default), Table and Nodes kept in the URL and the
  browser, cluster selector, live states over SSE with a live indicator and reconnection, counts refreshed
  every 30 s and updated in place, a switch per app, a stop being confirmed on the
  switch itself with a second click, a lock for protected apps, a detail panel, the history, light and dark themes, a bottom tab bar on phones, icons
  with labels, 44 px targets and reduced motion. Screenshots in `docs/images/` from
  `.github/scripts/screenshots.py` (demo data, no cluster needed). Docs: `docs/ui-cards.md`,
  `docs/ui-table.md`, `docs/ui-nodes.md`.
- Entrypoint `python -m kube_power.main`: the UI and API on port 8080, Prometheus metrics on port 9090
  (`kube_power_app_state`, `kube_power_actions_total`, `kube_power_freed_memory_bytes`,
  `kube_power_freed_cpu_cores`, `kube_power_cluster_reachable`; Basic auth when `auth.metricsPublic` is false).
- Image `ghcr.io/arcanexus/kube-power` (non-root user 65532, read-only root filesystem with `/tmp` only) and
  Helm chart `oci://ghcr.io/arcanexus/charts/kube-power`: ClusterRole without `delete` or `create` on
  workloads, Role limited to the history ConfigMap and the named Secrets, NetworkPolicy, ServiceMonitor,
  Ingress, optional Dex, cluster Secrets from values. Docs: `docs/chart-values.md`.
- Release pipelines like kube-tower's: the image built on every PR and published for `main` and tags
  `vX.Y.Z` (`linux/amd64`, `linux/arm/v7`, `linux/arm64`; `latest` for final tags only), the chart pushed to
  `oci://ghcr.io/arcanexus/charts/kube-power`, and the GitHub Release written from the CHANGELOG
  (`.github/scripts/release.py` checks that the tag matches `pyproject.toml` and `Chart.yaml`).
- End-to-end test on kind (`tests/e2e/run.sh`): Argo CD, a root-like parent Application with self-heal and
  `ignoreDifferences` on `/spec/syncPolicy/automated/enabled` (`RespectIgnoreDifferences=true`), a demo app
  whose Deployment has no `replicas` in git plus a CronJob, and a fake operator recreating its worker; each is
  stopped and started through the API, auto-sync stays paused for 120 s, and the replicas come back.
- Documentation: quick start, installation, upgrading, permissions, security, troubleshooting and development
  pages, the UI page split into one page per view; the GitHub wiki generated from `docs/` on every merge to
  main (`.github/scripts/docs_to_wiki.py`, a page missing from its list fails the tests), and the product
  website `site/` on GitHub Pages with the screenshots of `docs/images/`. README with features, screenshots
  and quick start.
