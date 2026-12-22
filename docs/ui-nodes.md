# Nodes view

One bar per node, as long as its memory, split into what each app **really uses** there. The hatched block is the rest
of what the node uses: the system, its cache and the pods of no app. What is left is really free. The dashed line marks
the memory reserved by the pods (their requests), which is what Kubernetes looks at to place a new pod: a node can
be mostly free and still refuse one. A node using more than 80 % of its CPU or memory is marked **loaded**. Clicking a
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
- **An app that is off**, in the list under the nodes: each node says whether the app should fit there, or how much
  memory or CPU is missing. Where it fits, a dashed block shows the memory it takes back; in orange when the node has the
  room to reserve but its memory runs short.

![Pointing at an app that runs on two nodes](images/nodes-hover.png)

Whether an app fits is an estimate: its requests against what is not reserved on the node, as Kubernetes does, but
with all its pods on the same node and without its placement rules (affinity, volumes). A cordoned or tainted node is said
to take no new pod.

On a touch screen there is no pointing: tapping a block opens the detail panel, with the same figures.

## Where the figures come from


| Figure | Source |
|---|---|
| Memory of each app | RSS from the [Prometheus](clusters.md) of the cluster, or metrics-server without one |
| Memory and CPU of the node | metrics-server |
| Reserved memory | the requests of the pods |

A node that is not measured (no metrics-server, or a Prometheus that does not answer) shows its reserved memory
instead, and a message says so. "Loaded" is then more than 80 % reserved.

Under the nodes of each cluster, **Off on …** lists the apps that are off, which are on no node: the memory each one
takes back, its switch, and a dashed bar of that memory at the scale of the largest node of the cluster. That memory is
what the app used just before it was turned off; if it was not measured then (or the app was turned off by an older
version), its 7-day peak; else what it reserves. The total freed at the top of this view adds up these figures, while
the Cards and Table views add up the requests. An app being turned on stays there until it is on.

The [search and the state filter](ui-cards.md#search-and-state-filter) work here too: the blocks of the other apps
are dimmed. A bar shows where the memory goes, so that the app to turn off to make room on a node is easy
to find. The detail panel is the one of the [Cards view](ui-cards.md#detail-panel). The view is `?view=nodes`.
