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
| protected | `argocd`, `kube-power` and the apps of `protected` | no switch | - |
| unstoppable | a DaemonSet or a HorizontalPodAutoscaler in the app | no switch, the reason is shown | - |

An operator recipe can refuse a stop while a pod of its namespaces carries a label (`blockIfPods`), for
example `ansible-awx-job-id` while an automation job runs. See [configuration](configuration.md#operator-recipes).

## Stop, step by step

1. The app must have a switch, no other action may be running for it, and the recipe's checks must pass.
2. The Application gets `power.arcanexus.com/state: stopping`, `by` (the user) and `at` (the time).
3. Auto-sync is paused: `spec.syncPolicy.automated.enabled: false` (Argo CD 3.1 and later), keeping the
   rest of the sync policy; `power.arcanexus.com/autosync: "true"` records that kube-power paused it. An
   Application synced by hand, or whose auto-sync someone else paused, is left as it is.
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
4. When the Application is Synced and Healthy and the restored workloads have their replicas ready, the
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
  syncPolicy:
    automated: {prune: true, selfHeal: true}
    syncOptions:
      - RespectIgnoreDifferences=true
```
