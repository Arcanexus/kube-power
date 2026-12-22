# Table view

One row per app, sorted by reserved memory; every column sorts. The
[search and the state filter](ui-cards.md#search-and-state-filter) are those of the Cards view, and the namespace
and kind filters narrow the list further. The actions start with the links to Argo CD and to the app, always in
the same place, then the switch, then **Resume** or **Turn back on** when an action was interrupted or failed.

An app that is off has a red edge, a grey row and what it frees in place of its reserved memory; an app in error
has a red row.

![Table view](images/table.png)

The columns have fixed widths. Narrower screens hide the least useful ones first (category and jobs, then cluster and
CPU, then pods), and on phones each app is one line of a list: its name, state, memory and switch. The rest is in
the detail panel.

The switch, the confirmation and the detail panel work as in the [Cards view](ui-cards.md#turning-an-app-off);
the states are listed [there](ui-cards.md#states). The view is `?view=table`.
