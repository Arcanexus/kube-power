# kube-power design (v1)

kube-power is a small web app that turns applications managed by Argo CD off and on by hand, on one
or several Kubernetes clusters, to free CPU and memory, without breaking the GitOps loop and without
ever deleting data. It follows kube-tower's principles and configuration formats, stays stateless,
and is fully independent of kube-tower.

## Goals

- One page that lists every Argo CD Application with its state (on, off, in progress), its pods and
  jobs, and the CPU and memory it reserves (requests), may use (limits), uses now (metrics-server)
  and used at peak over 7 days (Prometheus, optional).
- Turn an app off or on in one click, including large operator-managed apps (for example an AWX or
  Ascender operator and its Postgres).
- On start, the app comes back exactly as git describes it, with its data.
- Know who turned what off, and when.
- Several clusters, registered like kube-tower does.
- Login like kube-tower: built-in admin, local accounts, OIDC, optional Dex, API keys, roles limited
  to clusters.

## Non-goals (v1)

- No automatic wake-up when someone opens the URL of an app that is off: an app that is off answers
  with an ingress error, as expected.
- No automatic stop on inactivity, no schedules (schedules came later: `2026-12-22-schedules-design.md`).
- No change to git.
- Later: multi-select, profiles (named groups of apps), per-node simulation before stopping, advice,
  dependencies between apps, forgotten apps, a dashboard widget, notifications.

## Anti-goals

- Losing data: no PVC, database, Secret, Service or Ingress is ever deleted or changed.
- Argo CD restarting an app behind the user's back, or staying paused after a start.
- Being able to stop what everything else depends on (Argo CD, the identity provider, the ingress,
  external-secrets, storage drivers, kube-power itself).
- Stopping an automation platform in the middle of a job.
- Having to edit every Application in git for kube-power to work.

## Approaches considered

| Approach | Verdict |
| --- | --- |
| **kube-power, own app (chosen)** | Pauses Argo CD auto-sync, then scales to 0 with a recipe per kind of app. Covers operator-managed apps, gives a view of resources, needs no change to the Applications. |
| Sablier (Traefik plugin) + an admin page | Wakes apps on the first request, but needs a plugin downloaded by Traefik, an `ignoreDifferences` on replicas in every Application, cannot handle operators, and has no UI. Automatic wake-up is not wanted. |
| A job in an automation platform (AWX/Ascender) with a form | No UI to write, but no view of resources, and the platform cannot turn itself off or on. |
| A switch in git (`enabled: false`) | Pure GitOps, but a commit per click, a minute of delay, and deleting/recreating Applications puts data at risk. |

## How it works

kube-power never deletes anything: it pauses Argo CD's auto-sync, sets replicas to 0 while writing
the previous values down, and does the reverse on start. All state lives in annotations in the
clusters, so the app has no database.

### Pausing Argo CD

- kube-power sets `spec.syncPolicy.automated.enabled: false` on the Application (field available
  since Argo CD 3.1). Argo CD keeps the rest of the sync policy and stops self-healing.
- With an app-of-apps, the parent would put `enabled` back. The parent gets, once, an
  `ignoreDifferences` on that field and on the `power.arcanexus.com/*` annotations of Applications,
  with `RespectIgnoreDifferences=true` (documented in `docs/recipes.md`).
- Fallback if the field is not enough on a given Argo CD version: remove the `automated` block and
  keep it in an annotation to put it back on start.

### Recipes

| Kind | When | Stop | Start |
| --- | --- | --- | --- |
| simple | default | Deployments and StatefulSets of the Application's `status.resources` to 0, CronJobs `suspend: true` | previous replicas and `suspend` restored, then auto-sync |
| operator | declared in the config | the operator first, wait for its pods to go, then every Deployment and StatefulSet of the declared namespaces to 0, including those the operator created | StatefulSets (databases) first, then Deployments, then the operator, then auto-sync |
| protected | listed in the config | no switch | - |
| unstoppable | detected: a DaemonSet or a HorizontalPodAutoscaler in the app | no switch, reason shown | - |

The previous value is written to `power.arcanexus.com/replicas` (or `/suspend`) on each object,
because when a chart does not set `replicas`, Argo CD sees no difference and would leave the app at 0.

### Stop, step by step

1. Check that the app is neither protected nor already changing, then run the recipe's checks (an
   operator recipe can refuse while a pod carries a label, for example a running automation job).
2. Annotate the Application: `state=stopping`, `by=<user>`, `at=<date>`, the requests it frees.
3. Pause auto-sync.
4. Apply the recipe, writing the previous values on each object (only if not already written).
5. Wait until no pod of the app is left (5 min at most), then `state=off`. Past that: `state=error`
   with the remaining pods.

### Start, step by step

1. `state=starting`.
2. Put the written values back, in the recipe's order, and remove the objects' annotations.
3. Re-enable auto-sync: Argo CD applies on the way the commits that arrived while the app was off.
4. Wait for Synced and Healthy (10 min at most), then remove the Application's `power.*`
   annotations. Past that: `state=error`, auto-sync stays on.

### Edge cases

- kube-power restarting during an action: an app in `stopping` or `starting` shows "interrupted"
  with Retry; every step can be replayed without side effects.
- Node or cluster reboot: apps that are off stay off, the state is in the cluster.
- One action at a time per app; several apps may change at the same time.

## Clusters

- The cluster kube-power runs in is always there (`clusters.inCluster`, can be turned off). Other
  clusters are registered like in kube-tower: one Secret per cluster in the kube-power namespace, in
  the Argo CD format (`name`, `server`, `config`) or with a `kubeconfig` key, referenced by
  `clusters[].existingSecret` in the chart, or Argo CD's own cluster Secrets (`useArgocdSecrets`).
- For each cluster, the config says where its Applications live: an Argo CD in the cluster itself
  (default, namespace `argocd`), or a central Argo CD on another registered cluster, Applications then
  filtered by `spec.destination.server` or `name`. Application changes go to the Argo CD cluster,
  scaling to the target cluster.
- Each cluster may set `argocd.url` (links to the app in Argo CD) and `prometheus.url`.
- An unreachable cluster shows an error without blocking the others.

## Numbers

| Source | Gives |
| --- | --- |
| Kubernetes (pod requests, limits) | what the app reserves and its ceiling; requests are what frees room for the scheduler |
| metrics-server | current CPU (and memory, for a cluster without a Prometheus) |
| Prometheus (optional) | current memory (RSS) and 7-day peak CPU and memory, from `container_cpu_usage_seconds_total` and `container_memory_rss` |

An app that is off keeps the numbers saved at stop, to show what it frees.

## Real time

Only the state (on, stopping, off, starting, error, interrupted) is pushed in real time: kube-power
watches Applications and workloads and pushes changes to browsers with Server-Sent Events. Pod and job
counts are read every 30 seconds and on each state change; metrics-server every 15 seconds; Prometheus
every 5 minutes.

## Security

- Login exactly like kube-tower, same settings (`auth.*`). Roles: `readonly` sees everything and
  changes nothing; `admin` has everything; custom roles with permissions and clusters. Permissions:
  `power` (stop, start), `profiles` (later), `logs`, `settings`.
- Actions are POSTs with CSRF protection and an origin check.
- A NetworkPolicy only lets the ingress controller reach the web port and Prometheus the metrics port.
- Kubernetes permissions: no delete or create verb on workloads (full list in the plan).
- Each action creates a Kubernetes Event on the Application and a JSON log line; the last 100 actions
  are kept in the `kube-power-history` ConfigMap.

## User interface

Three views of the same list, switched in one click: **Cards** (default), **Table**, **Nodes**,
kept in the URL (`?view=`) and in the browser. A shared header holds the cluster selector (with "All
clusters"), the view switch, a live indicator, history and the user menu. Explicit icons wherever
text is not needed (RAM, CPU, pods, jobs, Argo CD link, app link, history, view switch, lock for
protected apps), each with an `aria-label` and a tooltip; the stop confirmation keeps full sentences
and names the app on its button.

- **Cards**: apps grouped by category (label `power.arcanexus.com/category` on the Application),
  namespace or cluster; a real switch per card; one column on phones, up to four on wide screens.
- **Table**: one row per app, sortable columns (RAM reserved by default), filters by state,
  namespace and kind.
- **Nodes**: one bar per node split into apps by reserved memory (or CPU); clicking a block opens
  the detail panel; nodes over 80 % marked "loaded" in words, not only color.
- **Detail panel**: state and action, links, resources with a 7-day sparkline, what will be scaled
  to 0, pods and jobs, the app's history.
- **States**: each state has a shape and a word, not only a color; 4.5:1 contrast; keyboard only
  works; state changes announced in an `aria-live` region; 44 px touch targets; motion stops under
  `prefers-reduced-motion`; bottom tab bar on phones, like kube-tower.

## Repository, CI and documentation

Organised like kube-tower: workflows `tests`, `e2e` (kind + Argo CD), `docker-publish` (multi-arch
`linux/amd64`, `linux/arm64`, `linux/arm/v7` on `ghcr.io/arcanexus/kube-power`), `helm-publish`
(`oci://ghcr.io/arcanexus/charts/kube-power`), `release` (tag `vX.Y.Z` must match `pyproject.toml`
and `Chart.yaml`, notes from `CHANGELOG.md`), `pages` (`site/` on GitHub Pages), `wiki` (`docs/`
published to the wiki); Dependabot for pip, Docker and GitHub Actions.
