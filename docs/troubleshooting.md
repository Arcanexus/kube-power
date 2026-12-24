# Troubleshooting

The logs of kube-power are in the [Administration page](ui-administration.md#logs), and in `kubectl -n kube-power logs deploy/kube-power`:
one JSON line per event, or coloured text with `config.logs.format: text`. Each stop and start has a line with `"event": "power"`. The history icon of the UI, the `kube-power-history` ConfigMap and
the Events of the Application (`kubectl -n argocd describe application <app>`) tell the same story.

## An app is in error

The card says why (`power.arcanexus.com/error` on the Application). The usual causes:

- **Stop timed out** (`timeouts.stop`, 5 min): a pod would not go, often a finalizer or a PodDisruptionBudget.
  The workloads are at 0 and auto-sync is still paused; stop again once the pod is gone.
- **Start timed out** (`timeouts.start`, 10 min): the Application never became Healthy (or Synced, when it was Synced at stop). The
  replicas were restored and auto-sync is on again; look at the app in Argo CD.
- **The pause of auto-sync was not kept**: Argo CD is older than 3.1 and drops `spec.syncPolicy.automated.enabled: false`
  (upgrade it), or an app of apps put it back at once ([app of apps](recipes.md#app-of-apps)). Nothing was turned off:
  **Turn back on** clears the error.

Stop or start again: every step can be replayed, the saved replicas are never overwritten.

## An app is "interrompue"

kube-power restarted in the middle of an action. Open it and click **Resume**: the action is finished
from where it was.

## Argo CD started the app again by itself

- An app of apps re-applied the child: add the [app of apps](recipes.md#app-of-apps) `ignoreDifferences`
  with `RespectIgnoreDifferences=true` to the parent.
- Someone synced the app by hand in Argo CD: a manual sync puts the manifests back; a workload without
  `replicas` in git stays at 0.

## An app has no switch

Its tooltip says why: protected (`argocd`, `kube-power`, `config.protected`), or it has a DaemonSet or an
HPA, which kube-power cannot stop cleanly.

## The stop button is disabled

An operator recipe found a running job (`blockIfPods`): wait for it to end.

## A schedule rule did nothing

- The history says "skipped", with the reason: a job was running, or the cluster did not answer, for 30 minutes.
- The rule has `force: false`: a start then only turns on what a rule turned off, not what someone turned off by hand.
- The Schedules page shows the apps the rule acts on and its next runs; the log has a line starting with `schedule <rule>` when its
  time comes. Without that line, check `timezone` and `paused` ([schedules](schedules.md)).

## A cluster is shown in red

kube-power cannot reach it: the card says the error. Check the cluster Secret and that
`deploy/remote-cluster-rbac.yaml` is applied there ([clusters](clusters.md)). The other clusters keep working.

## No CPU or memory use

The current CPU comes from metrics-server; the current memory (RSS) and the 7-day peaks come from Prometheus
(`clusters.prometheus.url`), which must scrape the kubelets' cAdvisor metrics (`container_memory_rss`). A
cluster without a Prometheus shows metrics-server's memory instead; with one that does not answer, the used
memory shows `–` rather than another metric, and the log says why. Without either, the detail panel shows
requests and limits only.

## The used memory is lower than in `kubectl top`

`kubectl top` shows the working set, which adds part of the file cache to the memory of the processes.
kube-power shows the RSS memory, without that cache, when the cluster has a Prometheus.

## The admin password

```sh
kubectl -n kube-power get secret kube-power-auth -o jsonpath='{.data.admin\.password}' | base64 -d; echo
```

Delete nothing to reset it: set a new `admin.password` in the Secret and restart the pod.
