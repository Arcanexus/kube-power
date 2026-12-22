# Nodes view

One bar per node, split into apps by reserved memory (hatched: pods of no app), with what is reserved and what is
free. A node over 80 % of its allocatable CPU or memory is marked **loaded**. Clicking a block opens the app.

![Nodes view](images/nodes.png)

The colour and the icon of a block are those of the [state](ui-cards.md#states) of its app: green when on, dashed
blue while it turns off or on, dashed orange when interrupted, red in error, grey with a lock when protected. A
block too narrow for its name shows its icon only; its tooltip has the name, state and memory.

Under the nodes of each cluster, **Off on …** lists the apps that are off, which are on no node: what each one
frees, its switch, and a dashed bar of the memory it takes back, at the scale of the largest node of the cluster.
An app being turned on stays there until it is on.

The [search and the state filter](ui-cards.md#search-and-state-filter) work here too: the blocks of the other apps
are dimmed. A bar shows where the reserved memory goes, so that the app to turn off to make room on a node is easy
to find. The detail panel is the one of the [Cards view](ui-cards.md#detail-panel). The view is `?view=nodes`.
