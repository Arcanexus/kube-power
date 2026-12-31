# Configuration

The reference of every setting of kube-power. kube-power reads `/etc/kube-power/config.yaml` (override
with `KUBE_POWER_CONFIG`); with the Helm chart, this file is rendered from `.Values.config`. The format is
kube-tower's: keys are camelCase, unknown keys are rejected at startup so typos are caught early, and
durations accept `30s`, `5m`, `6h`, `1d` or seconds. The `clusters` and `auth` sections are the same as
kube-tower's, so they can be copied from one to the other (except `auth.summaryPublic`, which is refused: `/api/summary`
needs a login like the rest of the API). The [Administration page](ui-administration.md) shows the configuration in use.

```yaml
logs:
  level: INFO                  # DEBUG, INFO, WARNING, ERROR (or $KUBE_POWER_LOG_LEVEL)
  format: json                 # json: one object per line, for log tools; text: in colour, for kubectl logs
protected: []                  # Applications that never get a switch, added to argocd and kube-power
protectedNamespaces: []        # apps with a resource in these namespaces get no switch; Argo CD's
                               # namespaces (clusters.argocd) and kube-power's own are always added
losesData: []                  # apps whose switch warns that a stop loses data, see below
operators: {}                  # operator recipes by Application name, see below
timeouts:
  stop: 5m                     # until the last pod of the app is gone, then the app is in error
  start: 10m                   # until Healthy (and Synced if it was at stop), then the app is in error
historySize: 100               # actions kept in the kube-power-history ConfigMap
trustedProxies: [127.0.0.0/8, 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, "::1/128", "fc00::/7"]
                               # whose X-Forwarded-* headers are believed, see below
mcp:
  enabled: false               # MCP server on /mcp, for an AI: needs auth.enabled, see the MCP page
  oauth:
    enabled: false            # login of the provider of auth.oidc, besides the API keys
    clientId: ""              # client of its own in the provider
    issuer: ""                # empty: the one of auth.oidc
    power: false              # true: these logins may also turn apps off and on
schedules:                     # stops and starts at given times, see the Schedules page
  timezone: Europe/Paris
  rules: []                    # name, action (stop, start), cron or at, until, timezone, apps, categories, clusters, force, paused
notifications:                 # messages when something fails, see the Notifications page
  language: en
  targets: []                  # name, type (ntfy, discord, telegram, webhook), url, urlFile, topic, chatId, tokenFile
clusters:
  inCluster: true              # the cluster kube-power runs in
  inClusterName: in-cluster
  namespace: ""                # where cluster Secrets live (default: pod namespace)
  secretNames: []              # cluster Secrets of that namespace, read by name
  listSecrets: false           # also list the labelled ones (reads every Secret of the namespace)
  secretLabelSelector: power.arcanexus.com/secret-type=cluster
  useArgocdSecrets: false      # also use Argo CD cluster Secrets
  argocdNamespace: argocd      # where those Secrets live
  argocdSecretNames: []        # Argo CD cluster Secrets read by name; empty: listed
  requestTimeout: 30
  execCommands: []             # commands kubeconfig exec plugins may run
  nodePoolLabels: [eks.amazonaws.com/nodegroup, cloud.google.com/gke-nodepool, kubernetes.azure.com/agentpool,
                   karpenter.sh/nodepool, node.kubernetes.io/pool]
  argocd:                      # where the Applications of the clusters live (default for every cluster)
    namespace: argocd          # namespace of the Application objects
    url: ""                    # Argo CD UI: each app links to <url>/applications/<namespace>/<app>
    cluster: ""                # registered cluster running a central Argo CD; empty: the cluster's own
  prometheus:                  # used memory (RSS) and 7-day peaks (optional)
    url: ""                    # e.g. http://prometheus-operated.monitoring:9090
    clusterLabel: ""           # one Prometheus for several clusters: the label that tells them apart
    clusterValue: ""           # its value for the cluster (default: the cluster's name)
    authHeaderEnv: ""          # Authorization header read from an env var...
    authHeaderFile: ""         # ...or a file (mounted Secret)
    headers: {}
  overrides: {}                # by cluster name: argocd and prometheus replacing the defaults above
auth:                          # login on the UI and the API, same settings as kube-tower
  enabled: false               # the chart sets true
  admin: true                  # built-in admin account, password in the auth Secret (admin.password)
  users: []                    # local accounts: name, role, passwordFile or passwordEnv
  roles: {}                    # other roles: permissions (power, profiles, logs, settings or *) and clusters
  anonymousRole: ""            # "" (login required) | readonly | a role of roles
  sessionDuration: 24h
  secretName: kube-power-auth  # admin.password and session.key, created with random values when missing
  secretDir: /etc/kube-power/auth
  metricsPublic: true
  apiKeys: []                  # name, role, keyFile or keyEnv, expires; keys are kp_ + 32 to 256 characters
  url: ""                      # URL users open kube-power with (needed by the SSO)
  oidc:
    issuer: ""                 # empty: no SSO
    clientId: ""               # empty: from $KUBE_POWER_OIDC_CLIENT_ID
    adminGroups: []
    readonlyGroups: []
    roleGroups: {}             # {role: [groups]}
    defaultRole: readonly
  dexUrl: ""                   # Dex served on <url>api/dex (Helm chart: dex.enabled)
```

## Roles and permissions

`readonly` sees everything and changes nothing; `admin` has every permission. Other roles are declared in
`auth.roles` with `permissions` (`power` to stop and start, `profiles` (later), `logs`, `settings`, or `*`)
and `clusters` (names or fnmatch patterns such as `lab-*`; empty: every cluster).

## Operator recipes

An app managed by an operator (AWX, Ascender...) is stopped with a recipe: the operator first, waiting for
its pods to go, then every Deployment and StatefulSet of the recipe's namespaces, including the ones the
operator created. On start: StatefulSets (databases) first, then Deployments, then the operator.

```yaml
operators:
  ascender:                    # name of the Application
    namespaces: [ascender]     # where the operator creates its workloads
    operatorKind: Deployment   # Deployment or StatefulSet
    operatorNamespace: ""      # default: the first of namespaces
    operatorSelector: control-plane=controller-manager   # label selector of the operator workload
    blockIfPods: ansible-awx-job-id   # stop refused while a pod carries this label (a running job)
```

`operatorSelector` and `blockIfPods` are Kubernetes label selectors: `key`, `!key`, `key=value`, `key!=value`,
`key in (a, b)`, `key notin (a, b)`, joined by commas (all must match). As in Kubernetes, `key!=value` also matches a pod
without that label: write `key,key!=value` to leave those out. A selector that is not valid stops kube-power at startup.

## Trusted proxies

Behind an ingress, `X-Forwarded-Proto` tells kube-power that the browser uses https (the session cookie is then `Secure`)
and `X-Forwarded-For` gives the address written in the login log. They are followed only when the request comes from an address
of `trustedProxies`, by default the private networks, where the ingress controller of most clusters is. Any pod is there too:
to be stricter, give the addresses of your ingress controller only.

```yaml
trustedProxies: [10.42.0.0/16]   # addresses or networks; [] believes no one, ["*"] everyone
```

A load balancer that reaches the pod from public addresses must be added to the list, else the cookie is not `Secure`.

## Apps that lose data

A stop deletes the pods, and with them what they keep outside a persistent volume. List the apps where this matters, by name or
pattern: their switch says it before turning them off, and their detail panel too. Nothing else changes, and a
[schedule rule](schedules.md) turns them off without asking.

```yaml
losesData: [speedtest-tracker]   # its database is in an emptyDir
```

## Schedules

```yaml
schedules:
  rules:
    - {name: media-night, action: stop, cron: "0 23 * * MON-FRI", until: "0 7 * * *", categories: [media]}
```

Every key, the crontab format, what a rule does and how rules combine: [schedules](schedules.md).

## Notifications

```yaml
notifications:
  language: en
  targets:
    - {name: phone, type: ntfy, url: https://ntfy.sh, topic: a-name-nobody-can-guess, tokenFile: /etc/kube-power/notifications/0/token}
```

With the chart, set them under `notifications` at the top of the values: it mounts the Secrets and writes the paths. Every type and its keys:
[notifications](notifications.md).

## A typical list of protected apps

Argo CD and kube-power are always protected. Add what everything else depends on:

```yaml
protected: [authentik, traefik, ingress-nginx, external-secrets, cert-manager, longhorn, csi-driver-nfs,
            kube-prometheus-stack]
```
