# Metrics

kube-power serves Prometheus metrics on its own port, **9090**, path `/metrics`, apart from the UI and the
API on port 8080. The chart has a `<release>-metrics` Service and, with `metrics.serviceMonitor.enabled`, a
ServiceMonitor for the Prometheus Operator; its NetworkPolicy lets in port 9090 from
`networkPolicy.prometheusNamespace` only.

When login is on (`auth.enabled`) and `auth.metricsPublic` is `false`, `/metrics` asks for Basic auth (a local
account or an API key as the password). The default, `metricsPublic: true`, leaves it open on its port.

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `kube_power_app_state` | gauge | `cluster`, `app` | 0 off, 1 on, 2 stopping, starting or interrupted, 3 error |
| `kube_power_actions_total` | counter | `cluster`, `app`, `action`, `result` | stops and starts that ended; `action` is `stop` or `start`, `result` the final state (`off`, `on`, `error`) |
| `kube_power_notifications_total` | counter | `target`, `result` | [messages](notifications.md) that left or not; `result` is `sent` or `failed` |
| `kube_power_freed_memory_bytes` | gauge | `cluster` | memory requests of the apps that are off |
| `kube_power_freed_cpu_cores` | gauge | `cluster` | CPU requests of the apps that are off |
| `kube_power_cluster_reachable` | gauge | `cluster` | 1 when the cluster answers, 0 otherwise |

Examples:

```promql
# memory freed on every cluster, in GiB
sum(kube_power_freed_memory_bytes) / 2^30

# actions that failed in the last day
sum by (cluster, app, action) (increase(kube_power_actions_total{result="error"}[1d]))

# an action left unfinished for more than 15 minutes
kube_power_app_state == 2 and on (cluster, app) (kube_power_app_state offset 15m == 2)
```
