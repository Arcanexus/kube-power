# Cards view

Three views show the same apps, switched in one click from the header (or the bottom tab bar on phones):
**Cards** (the default), **Table** and **Nodes**. The view is kept in the URL and remembered by the browser;
the cluster selector shows one cluster or all of them. The dot **live** says the states arrive live
(**reconnecting…** while kube-power is unreachable).

The other views: [Table](ui-table.md) and [Nodes](ui-nodes.md).

![Cards view](images/cards.png)

Apps grouped by category (the label `power.arcanexus.com/category` on the Application), namespace or
cluster, one column on phones and up to four on wide screens. Each card has its switch, its
state and cluster, its reserved memory and CPU, its pods (ready / expected), its running jobs, and icon links to
Argo CD and to the app itself. Everything has a fixed place, so that cards line up whatever their state.

## Search and state filter

The search field narrows the list while you type. It looks in the name, cluster, category and namespaces of
each app, ignores case and accents, and an app must match every word. **All / On / Off** keeps the apps that are
on or off, with how many there are; an app in transition, in error or interrupted counts as on. An app that
changes state enters or leaves the list at once. Next to it, the reserved memory freed by the apps that are off.
Search and filter work together, in the three views, and stay set in the browser tab when you change view or
grouping.

## States

Each state has an icon and a word, never only a colour, and every change is announced to screen readers:

| State | Word (English, French) | Meaning |
| --- | --- | --- |
| on | on, allumée | running as Argo CD deploys it |
| stopping | turning off…, extinction… | auto-sync paused, workloads going to 0 |
| off | off, éteinte | everything at 0, data kept; shows what it frees |
| starting | turning on…, démarrage… | saved replicas restored, waiting for Healthy (and Synced if it was at stop) |
| error | error, erreur | the action failed, with the reason; **Turn back on** starts it again |
| interrupted | interrupted, interrompue | kube-power restarted in the middle of an action: **Resume** finishes it |

The card of an app that is off has a red border and a greyed name, says what it frees and who turned it off, and
its link to the app is greyed, since it leads nowhere. The card of an app in error is filled in red.

A protected app shows a lock (**Protected**) instead of a switch, an app with a DaemonSet or an HPA a banned
sign (**No switch**) with the reason in its tooltip. Without the `power` permission the switches are greyed out and
the page is marked **read only**.

## Turning an app off

The stop is confirmed on the switch itself, no window opens: a first click turns it into a red **Turn off?** button, a
second click on it turns the app off. After 6 seconds, on Escape, or with a click elsewhere, it is a switch again and
nothing happened. A double click does not count as a confirmation.

![The switch asks for a confirmation](images/confirm.png)

What goes to 0 and what the app reserves are in its [detail panel](#detail-panel), with the reason when an operator
recipe blocks the stop (a running job). Such a stop is refused, and the reason shown at the bottom of the page.

kube-power deletes no volume claim, database, Secret or Ingress. But the pods go away, and with them what they
keep outside a persistent volume: an `emptyDir` is lost at the stop. The detail panel lists the ones of each app. Most
hold only temporary files; name the apps where it matters in [`losesData`](configuration.md#apps-that-lose-data), and
their switch asks **Turn off and lose data?** instead:

![The switch of an app that loses data](images/confirm-data.png)

Starting needs no confirmation: the switch starts the app at once.

## Detail panel

Clicking an app's name opens its state and action, its links, its requests, limits, current use and 7-day
peak (memory: RSS, from Prometheus), what goes to 0 (or comes back), the `emptyDir` volumes a stop empties, its pods and
its last actions.

![Detail panel](images/detail.png)

## History and theme

The calendar icon shows the [schedule rules](schedules.md); the next ones of an app are in its detail panel. The history icon lists the last actions (who, when, result, duration). The user menu chooses the light, dark or
automatic theme (the one of the system), the language, and logs out.

![Dark theme](images/dark.png)

## Version and About page

The version is at the bottom of every page, with a link to the **About** page (also in the user menu): the official
links (source code, website, documentation, releases, issues, vulnerability reports), what this instance runs (version,
start date, clusters, apps, API reference), the license, the image and chart, and the main components. With the `settings`
permission, it also lists the [notification targets](notifications.md) with the result of their last message, and sends them a test.

![About page](images/about.png)

## Languages

The UI is in English and in French. It follows the language of the browser, English when it has no translation, or
the one chosen in the user menu, kept in a cookie. Numbers, units (GiB or Gio) and dates follow it too. The API,
the logs and the errors reported by Kubernetes or Argo CD stay in English.
[Adding a language](development.md#languages) takes one file.

## Phones and tablets

The three views fit any width from 320 px. On phones the views move to a bottom tab bar and the table becomes a
list; every control outside the table header is at least 44 px high, but the names in the lists and the
**Resume** and **Turn back on** buttons of the cards. Animations stop when the system asks for reduced motion.

<img src="images/phone.png" alt="Cards on a phone" width="320">
