# Nodes view

One bar per node, as long as its memory, split into what each app **really uses** there. The hatched block is the rest
of what the node uses: the system, its cache and the pods of no app. What is left is really free. The dashed line marks
the memory reserved by the pods (their requests), which is what Kubernetes looks at to place a new pod: a node can
be mostly free and still refuse one. The gauge at the start of the row is the CPU the node uses. A node using
more than 80 % of its CPU is marked **CPU overload** and its gauge is orange; more than 80 % of its memory, **memory
overload** and the frame of its bar is orange. Clicking a
block opens the app.

![Nodes view](images/nodes.png)

The colour and the icon of a block are those of the [state](ui-cards.md#states) of its app: green when on, dashed
blue while it turns off or on, dashed orange when interrupted, red in error, grey with a lock when protected. A
block too narrow for its name shows its icon only; its tooltip has the name, state and memory.

## Pointing at an app

With a mouse (or the keyboard: `Tab` to reach an app, `Esc` to dismiss), the view shows what a stop or a start changes:

- **An app that is on**: its blocks stand out on every node, the others fade, a card gives its name, its memory on this
  node and on all of them and what it reserves, and each node it runs on says how much memory is free without it. A
  protected app cannot be stopped: its card only.
- **An app that is off**, in the list under the nodes: each node says whether the app should fit there, how many of its
  pods do, or why none can: the memory or the CPU missing, or the rule that keeps it away. A dashed block shows the memory
  the app takes back; in orange when the node has the room to reserve, but not the memory the app uses or its limit.
  A card gives how many of its pods find a place, all nodes together, what it reserves, its limits and its placement rules.

![Pointing at an app that runs on two nodes](images/nodes-hover.png)

![Pointing at an app that is off and needs a node with a label](images/nodes-placement.png)

Whether an app fits is an estimate, made as Kubernetes does from the pods a start creates (the replicas saved at the stop):

| Followed | Not followed |
|---|---|
| Requests of each pod against what is not reserved on the node (a limit without a request counts as a request) | Preferred affinities: they never keep a pod away |
| `nodeSelector` and required node affinity | Topology spread constraints |
| Taints and tolerations, cordoned nodes | Volumes bound to one node (local volumes) |
| Required affinity and anti-affinity between pods, except terms that choose namespaces by their labels | Ports of the host, priorities |
| Maximum number of pods of the node | The CronJobs of the app, which start nothing at once |

Limits never keep a pod away in Kubernetes: a limit over the free memory is a warning only. When kube-power no longer sees
the workloads of an app, because its operator creates them again, the app counts as one pod of the requests saved at the stop.

On a touch screen there is no pointing: tapping a block opens the detail panel, with the figures of the app but
not where it could go.

## Where the figures come from


| Figure | Source |
|---|---|
| Memory of each app | RSS from the [Prometheus](clusters.md) of the cluster, or metrics-server without one |
| Memory and CPU of the node | metrics-server |
| Reserved memory | the requests of the pods |

A node that is not measured (no metrics-server, or a Prometheus that does not answer) shows its reserved memory
instead, and a message says so. An overload is then more than 80 % reserved, for the CPU too.

Under the nodes of each cluster, **Off on …** lists the apps that are off, which are on no node: the memory each one
takes back, its switch, and a dashed bar of that memory at the scale of the largest node of the cluster. That memory is
what the app used just before it was turned off; if it was not measured then (or the app was turned off by an older
version), its 7-day peak; else what it reserves. The total freed at the top of this view adds up these figures, while
the Cards and Table views add up the requests. An app being turned on stays there until it is on.

The [search and the state filter](ui-cards.md#search-and-state-filter) work here too: the blocks of the other apps
are dimmed. A bar shows where the memory goes, so that the app to turn off to make room on a node is easy
to find. The detail panel is the one of the [Cards view](ui-cards.md#detail-panel). The view is `?view=nodes`.
