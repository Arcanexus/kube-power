# Cards view

The UI is in French. Three views show the same apps, switched in one click from the header (or the bottom
tab bar on phones): **Cartes** (the default), **Tableau** and **Nœuds**. The view is kept in the URL and
remembered by the browser; the cluster selector shows one cluster or all of them. The dot **en direct**
says the states arrive live (**reconnexion…** while kube-power is unreachable).

The other views: [Table](ui-table.md) and [Nodes](ui-nodes.md).

![Cards view](images/cards.png)

Apps grouped by category (the label `power.arcanexus.com/category` on the Application), namespace or
cluster, one column on phones and up to four on wide screens. Each card has its switch, its reserved memory
and CPU, its pods (ready / expected), its running jobs, and icon links to Argo CD and to the app itself.

## Search and state filter

The search field narrows the list while you type. It looks in the name, cluster, category and namespaces of
each app, ignores case and accents, and an app must match every word. The **État** filter keeps one state,
such as **allumée** or **éteinte**; an app that changes state enters or leaves the list at once. Both work
together, in this view and in the [Table view](ui-table.md), and stay set in the browser tab when you change
view or grouping.

## States

Each state has an icon and a word, never only a colour, and every change is announced to screen readers. The card of an app that is off also has a red border:

| State | Word | Meaning |
| --- | --- | --- |
| on | allumée | running as Argo CD deploys it |
| stopping | extinction… | auto-sync paused, workloads going to 0 |
| off | éteinte | everything at 0, data kept; shows what it frees |
| starting | démarrage… | saved replicas restored, waiting for Healthy (and Synced if it was at stop) |
| error | erreur | the action failed, with the reason; stop or start again |
| interrupted | interrompue | kube-power restarted in the middle of an action: **Reprendre** finishes it |

A protected app shows a lock (**Protégée**) instead of a switch, an app with a DaemonSet or an HPA a banned
sign (**Pas d'interrupteur**) with the reason in its tooltip. Without the `power` permission the switches
are greyed out and marked **lecture seule**.

## Turning an app off

The switch asks first, in full sentences: what goes to 0, what it frees, and that no data is deleted. The
button names the app. A stop that an operator recipe blocks (a running job) is disabled with the reason.

![Stop confirmation](images/confirm.png)

Starting needs no confirmation: the switch starts the app at once.

## Detail panel

Clicking an app's name opens its state and action, its links, its requests, limits, current use and 7-day
peak (memory: RSS, from Prometheus), what goes to 0 (or comes back), its pods and its last actions.

![Detail panel](images/detail.png)

## History, theme and phones

The history icon lists the last actions (who, when, result, duration). The user menu switches between the
light, dark and automatic themes and logs out.

![Dark theme](images/dark.png)

On phones the views move to a bottom tab bar; every control is at least 44 px high, and animations stop
when the system asks for reduced motion.

<img src="images/phone.png" alt="Cards on a phone" width="320">
