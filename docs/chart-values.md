# Chart values

Every value of the Helm chart `oci://ghcr.io/arcanexus/charts/kube-power`. The application settings under
`config` are listed in [configuration](configuration.md); the guides explain each feature ([clusters](clusters.md),
[authentication](authentication.md), [roles](rbac.md), [recipes](recipes.md)). The full list with comments is the
chart's [values.yaml](../charts/kube-power/values.yaml). The keys are kube-tower's wherever kube-tower has the
same thing.

| Value | Default | Description |
| --- | --- | --- |
| `image.repository` | `ghcr.io/arcanexus/kube-power` | Image (amd64, arm64, arm/v7; the arm/v7 one has no [MCP server](mcp.md)) |
| `image.tag` / `image.pullPolicy` | chart `appVersion` / `IfNotPresent` | Image tag (also the version shown by the UI) |
| `replicaCount` | `1` | Keep 1: an action runs in the pod that received it (`Recreate` strategy) |
| `serviceAccount.create` / `.name` / `.annotations` | `true` / `""` / `{}` | ServiceAccount of the pod |
| `rbac.create` | `true` | ClusterRole (get/list/watch/patch on Applications, Deployments, StatefulSets, their `/scale`, CronJobs; get/list/watch on DaemonSets, HPAs, pods, nodes, Ingresses; metrics; create Events; **no delete, no create on workloads**) and a Role in the release namespace (history ConfigMap, auth and cluster Secrets by name) |
| `config.protected` | `[]` | Apps never switched off, besides `argocd` and `kube-power` |
| `config.protectedNamespaces` | `[]` | Apps with a resource in these namespaces get no switch; Argo CD's namespace and kube-power's own are always added |
| `config.losesData` | `[]` | Apps (names or patterns) whose switch warns that a stop loses data, see [configuration](configuration.md#apps-that-lose-data) |
| `config.operators` | `{}` | Operator recipes by Application name, see [recipes](recipes.md) |
| `config.timeouts.stop` / `.start` | `5m` / `10m` | Until the last pod is gone / until Healthy (and Synced, if it was at stop) |
| `config.historySize` | `100` | Actions kept in the `kube-power-history` ConfigMap |
| `config.trustedProxies` | private networks | Addresses whose `X-Forwarded-*` headers are believed, see [configuration](configuration.md#trusted-proxies) |
| `config.mcp.enabled` | `false` | MCP server on `/mcp`, for an AI, see [MCP](mcp.md). Needs `auth.enabled`; not in the arm/v7 image |
| `config.mcp.oauth.enabled` | `false` | OAuth 2 login on `/mcp` with the provider of `auth.oidc`, besides the API keys, see [MCP](mcp.md#log-in-with-oauth-2). Needs `auth.url` |
| `config.mcp.oauth.clientId` | `""` | Its client in the provider, public, not the one of `auth.oidc` |
| `config.mcp.oauth.issuer` | `""` | Its issuer, when it is not `auth.oidc.issuer` (Authentik) |
| `config.mcp.oauth.power` | `false` | `true`: these logins may also turn apps off and on, when the role of the person allows it |
| `config.schedules.timezone` | `Europe/Paris` | Time zone of the schedule rules |
| `config.schedules.rules` | `[]` | Stops and starts at given times, see [schedules](schedules.md) |
| `config.clusters.argocd.namespace` / `.url` | `argocd` / `""` | Where the Applications live, and the Argo CD UI each app links to |
| `config.clusters.prometheus.url` | `""` | Prometheus of the used memory (RSS) and the 7-day peaks (empty: none, the used memory is metrics-server's) |
| `clusters` | `[]` | Other clusters, as in kube-tower: `name` with `server` and `config` or `kubeconfig` (the chart creates the Secret), or `existingSecret` |
| `clusters[].argocd.url` / `.namespace` / `.cluster` | `""` / `argocd` / `""` | Argo CD of that cluster; `cluster`: its Applications are in the Argo CD of another registered cluster |
| `clusters[].prometheus.url` / `.existingSecret` / `.key` | `""` / `""` / `authorization` | Prometheus of that cluster, and the Secret holding its `Authorization` header |
| `notifications.language` | `en` | Language of the messages, `en` or `fr` |
| `notifications.targets[]` | `[]` | Who gets a message when something fails: `name`, `type` (`ntfy`, `discord`, `telegram`, `webhook`), `url`, `topic`, `priorities`, `chatId`, `existingSecret`, `urlKey`, `tokenKey`, see [notifications](notifications.md) |
| `auth.enabled` | `true` | Login on the UI and the API, see [authentication](authentication.md) |
| `auth.admin` | `true` | Built-in `admin` account, password in the auth Secret |
| `auth.users[]` | `[]` | Local accounts: `name`, `role`, `existingSecret`, `passwordKey` |
| `auth.apiKeys[]` | `[]` | API keys: `name`, `role`, `existingSecret`, `key` (`apiKey`), `expires` |
| `auth.roles` | `{}` | Other roles: `permissions` (`power`, `profiles`, `logs`, `settings`, `*`) and `clusters`, see [RBAC](rbac.md) |
| `auth.anonymousRole` | `""` | Role of the visitors who are not logged in (empty: they must log in) |
| `auth.sessionDuration` | `24h` | Length of a session |
| `auth.existingSecret` | `""` | Secret with `admin.password` and `session.key` (empty: kube-power creates `<release>-auth`) |
| `auth.metricsPublic` | `true` | `false`: the metrics port needs the Basic auth of a local account |
| `auth.url` | `""` | URL users open kube-power with (OIDC callback) |
| `auth.oidc.*` | see values | Single sign-on, as in kube-tower: `issuer`, `existingSecret` (`clientId`, `clientSecret`), `scopes`, claims, `adminGroups`, `readonlyGroups`, `roleGroups`, `defaultRole`, `caFile` |
| `dex.enabled` / `.name` / `.connectors` / `.image` / `.resources` | `false` / `Dex` / `[]` / `ghcr.io/dexidp/dex:v2.46.1` / 10m, 32Mi | A Dex served on `<auth.url>/api/dex` |
| `ntfy.enabled` / `.url` / `.topic` / `.existingSecret` | `false` / `""` / `kube-power` / `""` | An [ntfy server](notifications.md#ntfy-of-the-chart) of your own, added to the targets: its public address, where kube-power writes, the Secret with `users`, `tokens` and `token` |
| `ntfy.priorities` | `{}` | How loud each kind of message is, see [priorities](notifications.md#priorities) |
| `ntfy.retention` / `.existingClaim` / `.config` | `12h` / `""` / `{}` | How long it keeps the messages (`0`: not at all); their PVC; more keys of its `server.yml` |
| `ntfy.ingress.enabled` / `.className` / `.annotations` / `.tls` | `false` / `""` / `{}` / `[]` | Ingress for the host of `ntfy.url` |
| `ntfy.image` / `.resources` / `.nodeSelector` / `.tolerations` / `.affinity` | `docker.io/binwiederhier/ntfy:v2.39.0` / 10m, 32Mi / `{}` / `[]` / `{}` | Pod settings |
| `service.type` / `.port` | `ClusterIP` / `80` | Service of the UI and the API |
| `service.metricsPort` | `9090` | Service `<release>-metrics`, for Prometheus only (never routed by the ingress) |
| `ingress.enabled` / `.className` / `.annotations` / `.host` / `.path` / `.pathType` / `.tls` | `false` / `""` / `{}` / `kube-power.example.com` / `/` / `Prefix` / `[]` | Ingress of the UI |
| `metrics.serviceMonitor.enabled` / `.interval` / `.scrapeTimeout` / `.labels` / `.metricRelabelings` | `false` / `1m` / `""` / `{}` / `[]` | ServiceMonitor on the metrics port |
| `networkPolicy.enabled` | `false` | NetworkPolicy of the pod |
| `networkPolicy.ingressNamespace` | `kube-system` | The only namespace that reaches the web port (the ingress controller) |
| `networkPolicy.prometheusNamespace` | `monitoring` | The only namespace that reaches the metrics port |
| `networkPolicy.egress.ports` / `.to` / `.extra` | 443, 6443, 9090 / `[]` / `[]` | Where the pod may go (API servers, Prometheus, OIDC provider, notification targets) |
| `podSecurityContext` / `securityContext` | user 65532, read-only root filesystem, no capability | Security of the pod; `/tmp` is an `emptyDir`, nothing else is writable |
| `resources` | requests 50m, 96Mi; limit 256Mi | Resources of the pod |
| `startupProbe` / `livenessProbe` / `readinessProbe` | see values | `/healthz`, and `/readyz` (every cluster listed once) |
| `podAnnotations` / `podLabels` / `extraEnv` / `extraVolumes` / `extraVolumeMounts` | empty | Extras of the pod |
| `nodeSelector` / `tolerations` / `affinity` | empty | Scheduling |
