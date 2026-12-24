# How apps are turned off and on

kube-power never deletes anything. To turn an app off it pauses the Argo CD auto-sync of its
Application, sets its replicas to 0 and writes the previous values down; to turn it on it does the
reverse. All its state is in `power.arcanexus.com/*` annotations in the clusters, so kube-power has no
database and can restart at any time.

## Kinds of apps

| Kind | When | Stop | Start |
| --- | --- | --- | --- |
| simple | default | the Deployments and StatefulSets of the Application's `status.resources` to 0, its CronJobs `suspend: true` | the previous replicas and `suspend` back (StatefulSets first), then auto-sync |
| operator | `operators.<app>` in the config | the operator first, waiting for its pods to go, then every Deployment and StatefulSet of the recipe's namespaces to 0, including those the operator created | StatefulSets (databases) first, then Deployments, then the operator, then auto-sync |
| protected | `argocd`, `kube-power`, the apps of `protected`, and any app with a resource in Argo CD's namespace, kube-power's own or `protectedNamespaces` | no switch (an app stopped before it became protected can still be started) | - |
| unstoppable | a DaemonSet or a HorizontalPodAutoscaler in the app | no switch, the reason is shown | - |

An operator recipe can refuse a stop while a pod of its namespaces carries a label (`blockIfPods`), for
example `ansible-awx-job-id` while an automation job runs. The pods are read live when the stop is asked, not from the
30-second cache, and a stop is refused when they cannot be read. See [configuration](configuration.md#operator-recipes).

## Stop, step by step

1. The app must have a switch, no other action may be running for it, and the recipe's checks must pass.
2. The Application gets `power.arcanexus.com/state: stopping`, `by` (the user), `at` (the time) and
   `synced` (`"true"` if Argo CD showed it Synced at that moment, else `"false"`; a retry keeps the first value).
3. Auto-sync is paused: `spec.syncPolicy.automated.enabled: false` (Argo CD 3.1 and later), keeping the
   rest of the sync policy; `power.arcanexus.com/autosync: "true"` records that kube-power paused it. An
   Application synced by hand, or whose auto-sync someone else paused, is left as it is. If Argo CD does not keep the
   pause (before 3.1), the stop ends there in error and nothing is turned off.
4. Each workload gets `power.arcanexus.com/replicas` (or `/suspend` for a CronJob) with its live value,
   only if it has none yet, then is set to 0 (or suspended). The live value is saved because a chart that
   does not set `replicas` gives Argo CD nothing to restore.
5. When no pod of the app is left, `state: off`. After `timeouts.stop` (5 min), `state: error` with the
   pods still running.

## Start, step by step

1. `state: starting`.
2. The saved values are put back, in the recipe's order, and the workloads' annotations removed. A
   workload that was already at 0, or a CronJob already suspended, comes back at 0 or suspended.
3. Auto-sync is turned back on (only if kube-power paused it): Argo CD applies the commits that arrived
   while the app was off.
4. When the Application is Healthy, also Synced if it was Synced at stop (an app always OutOfSync because
   of a mutating webhook, or synced by hand, only needs to be Healthy), and the restored workloads have their replicas ready, the
   Application's `power.arcanexus.com/*` annotations are removed. After `timeouts.start` (10 min),
   `state: error`; auto-sync stays on.

Every step can be replayed: if kube-power restarts in the middle, the app shows "interrupted" and Retry
finishes the job without losing the saved replicas.

## App of apps

With an app of apps, the parent Application would put `enabled` back on its children. Give the parent,
once, an `ignoreDifferences` on that field and on the `power.arcanexus.com/*` annotations, with
`RespectIgnoreDifferences=true`:

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: root
  namespace: argocd
spec:
  # ...
  ignoreDifferences:
    - group: argoproj.io
      kind: Application
      jqPathExpressions:
        - .spec.syncPolicy.automated.enabled
        - .metadata.annotations["power.arcanexus.com/state"]
        - .metadata.annotations["power.arcanexus.com/by"]
        - .metadata.annotations["power.arcanexus.com/at"]
        - .metadata.annotations["power.arcanexus.com/error"]
        - .metadata.annotations["power.arcanexus.com/autosync"]
        - .metadata.annotations["power.arcanexus.com/requests"]
        - .metadata.annotations["power.arcanexus.com/synced"]
  syncPolicy:
    automated: {prune: true, selfHeal: true}
    syncOptions:
      - RespectIgnoreDifferences=true
```

## What kube-power reads, and how often

| What | Source | Refreshed |
| --- | --- | --- |
| state of the apps (on, stopping, off, starting, error, interrupted) | the Applications, watched | at once, pushed to the browsers |
| workloads (replicas, suspend) | Deployments, StatefulSets, CronJobs, watched | at once |
| pods and jobs, requests and limits | the pods | every 30 seconds, and when an action ends |
| current CPU | metrics-server (optional) | every 15 seconds |
| current memory | the RSS memory from Prometheus (`clusters.prometheus.url`): `container_memory_rss`; metrics-server for a cluster without a Prometheus | every 15 seconds |
| 7-day peak CPU and memory | Prometheus (optional, `clusters.prometheus.url`): `container_cpu_usage_seconds_total` and `container_memory_rss` | every 5 minutes |

Requests are what frees room for the scheduler. An app that is off keeps the requests saved at stop
(`power.arcanexus.com/requests` on its Application), to show what it frees. An app in `stopping` or
`starting` that no running kube-power is working on shows `interrupted`.

## History and audit

Each stop and start:

- adds an entry to the `kube-power-history` ConfigMap in kube-power's namespace (the last
  `historySize` actions, 100 by default, newest first): when, cluster, app, action, user (`schedule:<rule>` for a [schedule rule](schedules.md)), result, duration;
- creates a Kubernetes Event on the Application (`Stopped`, `Started`, `StopFailed`, `StartFailed`);
- logs one line with `"event": "power"`, `action`, `cluster`, `app`, `user`, `result` and `durationS` (a warning with the reason when it failed).
