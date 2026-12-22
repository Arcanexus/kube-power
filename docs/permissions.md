# Permissions

What kube-power may do in a cluster, from the chart's ClusterRole (the cluster it runs in) and
[`deploy/remote-cluster-rbac.yaml`](../deploy/remote-cluster-rbac.yaml) (a remote cluster). It has **no
`delete` verb on anything and no `create` on workloads**: it never removes nor adds a workload, a PVC, a
database, a Secret, a Service or an Ingress.

| Resources | Verbs | Why |
| --- | --- | --- |
| `argoproj.io` Applications | get, list, watch, patch | list the apps; pause and resume auto-sync; the `power.arcanexus.com/*` annotations |
| Deployments, StatefulSets and their `/scale` | get, list, watch, patch | scale to 0 and back; save the replicas in an annotation |
| CronJobs | get, list, watch, patch | suspend and resume; save `suspend` in an annotation |
| DaemonSets, HorizontalPodAutoscalers | get, list, watch | an app with one gets no switch |
| pods, nodes | get, list, watch | pods and jobs of each app, requests, the Nodes view |
| Ingresses | get, list, watch | the link to each app |
| `metrics.k8s.io` pods, nodes | get, list | current CPU, memory of the nodes, and memory of the apps of a cluster without a Prometheus (metrics-server) |
| `events.k8s.io` Events | create | one Event on the Application per stop and start |

In kube-power's own namespace only (a Role):

| Resources | Verbs | Why |
| --- | --- | --- |
| ConfigMap `kube-power-history` | get, update (create: once) | the history of the actions |
| Secret `kube-power-auth` | get (create: once, when the chart does not provide it) | admin password and session key |
| cluster Secrets, by name | get | credentials of remote clusters |
| Secrets | list (only with `clusters.listSecrets`) | find labelled cluster Secrets |

With `clusters.useArgocdSecrets`, a Role in Argo CD's namespace lets kube-power read Argo CD's cluster Secrets.
