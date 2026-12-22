# UI of apps that are on or off: design

Approved by Alex on 2026-12-22 on an interactive mockup (three views, light and dark, phone, tablet and
desktop, French and English).

## Goal

Tell at a glance which apps are off, in the three views, on any screen and in the user's language, with
everything aligned.

## Rules

- **Off** has a red outline only; **error** has a red background. Both keep an icon and a word.
- **Cards** all have the same height and the same places: name and switch, state and cluster, resources (or
  what the app frees when it is off), who and when (or the error), links. The link to an app that is off is
  greyed out, the one to Argo CD still works.
- **Table**: fixed column widths, one place per link and switch, a red left edge for an app that is off. Under
  720 px it becomes a list whose switch is always visible.
- **Nodes**: the colour of a block is the state of its app. The apps that are off are listed under the nodes of
  their cluster with their switch and a dashed bar at the scale of the largest node. The bars show the memory really
  used (apps, then the rest of the node hatched) over the capacity; a dashed line marks the requests. Not measured:
  the requests, with a message. A CPU gauge opens the row of each node; above 80 %, "CPU overload" and "memory
  overload" are two separate marks. Pointing at an app shows what its stop or its start changes on each node; where it
  could go is computed by the server (`placement.py`, a simplified scheduler: required rules only); nothing moves meanwhile. Touch screens have the detail panel, not the preview.
- **Toolbar**: the same search and All / On / Off filter in the three views, with counts and the memory freed.
- **Languages**: one JSON file per language in `src/kube_power/web/locales/`. The browser's language is used,
  English when it is not available; the user menu can force one (cookie). The API and the logs stay in English.
- **Stop**: confirmed on the switch, without a window (asked by Alex on 2026-12-22): the first click asks, the second
  stops the app.
- The theme and the language are chosen in the user menu.

## Approaches

- **Texts in JSON files read by the server and handed to the script** (chosen): one source for both, no build step.
- gettext: a compile step and a second mechanism for the script.
- Translating in the browser only: French or English would flash before the page is translated.
