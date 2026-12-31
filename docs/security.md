# Security

kube-power can make apps unavailable: who may use it, and what it can touch, matter.

## What it can and cannot do

- It never deletes anything and never creates a workload: see [permissions](permissions.md). Data (PVCs,
  databases), Secrets, Services and Ingresses are never changed.
- What everything depends on is protected: `argocd` and `kube-power` always, plus the apps of
  `config.protected`. A protected app has no switch and the API refuses it (409).
- An app with a DaemonSet or an HPA gets no switch, and an operator recipe refuses a stop while a job runs
  (`blockIfPods`).
- It only turns back on the auto-sync it paused itself (`power.arcanexus.com/autosync`).

## Who may do what

- Login is on with the chart. Only roles with the `power` permission may stop and start; a role can be
  limited to some clusters, and a user never sees the apps of the others, in the UI, the API or the live
  events ([roles](rbac.md)).
- Requests that change something are refused when they come from another site (`Sec-Fetch-Site`, else
  `Origin`); sessions are signed cookies, `HttpOnly`, `SameSite=Lax`, `Secure` behind HTTPS.
- Ten failed logins from an address (login page or Basic auth) and it has to wait 5 minutes; each one takes a second and is in the logs. Open
  sessions, the SSO and the API keys go on.
- The pages run no script but those of kube-power (`Content-Security-Policy`) and cannot be shown in a frame of another page. The only file
  from elsewhere is Swagger UI on `/api/docs`, in one version that the browser checks by its hash.
- [MCP](mcp.md) is off by default. An AI has the rights of its API key, or with OAuth 2 those of the person, reading only until
  `mcp.oauth.power` is true. A token must be signed by the provider for the client of the MCP, and opens nothing else than `/mcp`.
- `X-Forwarded-Proto` and `X-Forwarded-For` are followed from the [trusted proxies](configuration.md#trusted-proxies) only.
- The [notifications](notifications.md) leave the cluster with the names of apps, pods and clusters. The URLs and the tokens of their targets are
  read from mounted Secrets and never written in the logs, the API, the pages or the ConfigMap. With the [ntfy of the chart](notifications.md#ntfy-of-the-chart), they stay on the
  cluster and need an account to be read.
- The [Administration page](ui-administration.md) shows the configuration to the roles with the `settings` permission, every secret masked.
- Every action is in the history with the user, as an Event on the Application and in the logs.

## The pod

Non-root (65532), read-only root filesystem with only an emptyDir `/tmp`, no capability, `RuntimeDefault`
seccomp. With `networkPolicy.enabled`, only the ingress controller's namespace reaches the web port, only
Prometheus's namespace reaches the metrics port (9090, never on the ingress), and the pod may only reach
DNS and the ports of `networkPolicy.egress`.

The ServiceAccount may patch every Deployment, StatefulSet, CronJob and Application of the cluster: Kubernetes cannot limit a patch to the
replicas. Whoever gets its token, or may run commands in the pod, is close to an administrator of the cluster: keep the namespace of
kube-power for its administrators, and turn `networkPolicy.enabled` on.

## SBOM

From 1.2.0, each [GitHub Release](https://github.com/Arcanexus/kube-power/releases) has `kube-power-vX.Y.Z.spdx.json`: the packages of the image
(Alpine and Python) with their versions and licenses, in the SPDX format. A scanner reads it without the image:

```sh
gh release download v1.2.0 -R Arcanexus/kube-power -p '*.spdx.json'
trivy sbom kube-power-v1.2.0.spdx.json          # or: grype sbom:kube-power-v1.2.0.spdx.json
```

It is made from the digest of the published image, for `linux/amd64`. The images of the main branch have theirs in the artifacts of the
*Docker Build* run.

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md).
