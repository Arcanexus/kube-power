# Clusters

kube-power turns apps off and on in the cluster it runs in (`clusters.inCluster`, on by default, named
`clusters.inClusterName`) and in any other cluster registered like in kube-tower.

## Registering a remote cluster

1. Apply [`deploy/remote-cluster-rbac.yaml`](../deploy/remote-cluster-rbac.yaml) on the remote cluster: a
   ServiceAccount `kube-power-operator` with exactly the permissions kube-power needs (no delete, no create
   on workloads).
2. Create a Secret in kube-power's namespace, in the Argo CD format (`name`, `server`, `config`) or with a
   `kubeconfig` key: see [`deploy/cluster-secret.example.yaml`](../deploy/cluster-secret.example.yaml).
3. Reference it by name: Helm value `clusters[].existingSecret`, or `config.clusters.secretNames`.

Argo CD's own cluster Secrets can be reused with `clusters.useArgocdSecrets: true` (read by name with
`clusters.argocdSecretNames`, else listed in `clusters.argocdNamespace`). Kubeconfig exec plugins are
refused unless their command is listed in `clusters.execCommands`, and kubeconfig keys that read a file of
the pod are refused.

An unreachable cluster is shown with its error and does not block the others.

## Where the Applications live

Each cluster says where its Argo CD Applications are (`clusters.argocd`, or `clusters.overrides.<name>.argocd`):

- **Its own Argo CD** (default, `argocd.cluster` empty): the Applications of `argocd.namespace` in the
  cluster itself that deploy to it (`spec.destination` is `https://kubernetes.default.svc`, `in-cluster`,
  or the cluster's own server). An Application of that Argo CD deploying to another cluster belongs to
  that other cluster.
- **A central Argo CD** on another registered cluster (`argocd.cluster: hub`): the Applications of `hub`
  whose `spec.destination.server` is this cluster's server or whose `spec.destination.name` is its name.

Application changes (auto-sync paused and resumed, annotations) go to the cluster holding the
Applications; scaling goes to the target cluster.

```yaml
clusters:
  inClusterName: hub
  secretNames: [cluster-lab]
  argocd: {namespace: argocd, url: https://argocd.example.com}
  overrides:
    lab:
      argocd: {cluster: hub, namespace: argocd, url: https://argocd.example.com}
      prometheus: {url: http://prometheus.lab.example.com}
```
