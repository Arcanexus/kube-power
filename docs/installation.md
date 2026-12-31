# Installation

kube-power is one pod, installed with the Helm chart `oci://ghcr.io/arcanexus/charts/kube-power`. It
keeps no state of its own: what it needs to remember is written in the clusters, as `power.arcanexus.com/*`
annotations, the history ConfigMap `kube-power-history`, the auth Secret and Kubernetes Events.

## Requirements

- Kubernetes nodes on amd64, arm64 or arm/v7 (without the [MCP server](mcp.md) on arm/v7).
- Argo CD 3.1 or later, in the cluster or in a central cluster ([clusters](clusters.md)).
- Optional: metrics-server for the current CPU, Prometheus for the current memory (RSS) and the 7-day peaks.

## A values file

```yaml
ingress:
  enabled: true
  className: traefik
  host: power.example.com
  tls:
    - secretName: power-tls
      hosts: [power.example.com]
config:
  protected: [authentik, traefik, external-secrets, cert-manager, longhorn]
  clusters:
    argocd:
      namespace: argocd
      url: https://argocd.example.com
    prometheus:
      url: http://prometheus-operated.monitoring:9090
auth:
  url: https://power.example.com/
networkPolicy:
  enabled: true
  ingressNamespace: traefik
metrics:
  serviceMonitor:
    enabled: true
```

```sh
helm install kube-power oci://ghcr.io/arcanexus/charts/kube-power -n kube-power --create-namespace -f values.yaml
```

Every value is in [chart values](chart-values.md), every setting under `config` in [configuration](configuration.md).

## Protected apps

`argocd` and `kube-power` never get a switch. Add, by Application name, everything the rest depends on:
the identity provider, the ingress controller, external-secrets, cert-manager, the storage drivers, the
monitoring stack. A protected app shows a lock in the UI and the API refuses to stop it.

## Login

Login is on with the chart: the built-in `admin` account gets a random password in the Secret
`kube-power-auth`. Add local accounts, SSO (OIDC, or the chart's Dex) and API keys as described in
[authentication](authentication.md), and give people the least role they need ([roles](rbac.md)).

## With Argo CD

kube-power itself can be deployed by Argo CD. If an app of apps manages your Applications, add the
[app of apps](recipes.md#app-of-apps) `ignoreDifferences` to the parent once; no child Application needs
to change.

## Other clusters

See [clusters](clusters.md): one RBAC file to apply on the remote cluster, one Secret in kube-power's namespace.
