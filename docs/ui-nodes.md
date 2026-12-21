# Nodes view

One bar per node, split into apps by reserved memory (hatched: pods of no app). A node over 80 % of its
allocatable CPU or memory is marked **chargé**. Clicking a block opens the app.

![Nodes view](images/nodes.png)

A bar shows where the reserved memory goes, so that the app to turn off to make room on a node is easy to
find. The detail panel is the one of the [Cards view](ui-cards.md#detail-panel). The view is `?view=nodes`.
