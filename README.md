<h1 align="center">kube-power</h1>

<p align="center">
  <strong>Turn Argo CD applications off and on, by hand or on a schedule, to free CPU and memory on your Kubernetes clusters, without ever deleting data.</strong>
</p>

<p align="center">
  <a href="https://github.com/Arcanexus/kube-power/actions/workflows/tests.yml"><img src="https://github.com/Arcanexus/kube-power/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
  <a href="https://github.com/Arcanexus/kube-power/actions/workflows/tests.yml"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/Arcanexus/kube-power/main/.github/badges/coverage.json" alt="Coverage"></a>
  <a href="https://arcanexus.github.io/kube-power/"><img src="https://img.shields.io/badge/site-arcanexus.github.io-2563eb" alt="Website"></a>
  <a href="https://github.com/Arcanexus/kube-power/wiki"><img src="https://img.shields.io/badge/docs-wiki-2563eb" alt="Documentation"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Arcanexus/kube-power" alt="License"></a>
</p>

---

![kube-power: apps as cards with a switch each](docs/images/cards.png)

kube-power turns the Argo CD applications you do not need right now off, by hand or on a schedule, to free CPU and memory on
your clusters, and turns them back on in one click, exactly as they were. It pauses Argo CD's auto-sync
instead of fighting its self-heal, and it never deletes anything.

[Website](https://arcanexus.github.io/kube-power/) · [Documentation](https://github.com/Arcanexus/kube-power/wiki) · [Changelog](CHANGELOG.md)

## Features

| | |
| --- | --- |
| ⏻ **One switch per app** | Off: Deployments and StatefulSets to 0, CronJobs suspended. On: the replicas come back, even those no manifest says. |
| ☸ **Argo CD stays in charge** | Auto-sync paused with `automated.enabled: false` and turned back on after the start; no Application to change in git. |
| 🛡 **Nothing is ever deleted** | No `delete` verb, no `create` on workloads: PVCs, databases, Secrets, Services and Ingresses stay as they are. The switch of the apps you list as losing data says so first. |
| 🔒 **Protected apps** | Argo CD, kube-power and the apps you list never get a switch; nor do apps with a DaemonSet or an HPA. |
| ⚙ **Operators** | A recipe stops the operator first and refuses a stop while a job runs; databases start first. |
| 📊 **What it frees** | Requests, limits, current use (RSS memory from Prometheus) and 7-day peaks per app; a Nodes view of the CPU load of each node and the memory each app really uses on it and what the ones that are off take back; point at an app to see what each node gains without it, or where it would fit (requests, limits, node selectors, affinities, taints). |
| ⏰ **Schedules** | Rules in git, like a crontab with time zones, "first Friday" and "last day of the month", stop and start apps, whatever was done by hand unless the rule says `force: false`; a rule can have an end, repeat or run once, and the ones that overlap add up; the UI shows the week of each app, an agenda or the rules. |
| 🔔 **Told when it fails** | A message on ntfy, Discord, Telegram or your own webhook when a stop or a start fails, or when a rule gives up; on ntfy, as loud as the problem is serious. The chart can deploy the ntfy server too. |
| 🔎 **Find it fast** | Search as you type by name, cluster, category or namespace, and filter by state (all, on, off). |
| 📱 **Everywhere, in your language** | Phones, tablets and computers, light and dark, in English and in French. |
| 🌐 **Several clusters** | Its own cluster and any cluster registered with a Secret, with their own Argo CD or a central one. |
| 👤 **Who did what** | Login, SSO, API keys, roles limited to some clusters; every action in the history, as an Event and in the logs. |
| 📈 **Metrics and API** | `kube_power_*` on a port of their own, for Prometheus; the same data in JSON, with a summary for a home dashboard. |
| 🤖 **MCP server** | An AI such as Claude reads the apps, and turns them off and on if you allow it, with an API key or your own login (OAuth 2). Off by default ([MCP](docs/mcp.md)). |
| 🔧 **Administration** | The configuration in use, what differs from the defaults, the clusters and the API keys, read only and without any secret; the logs live and in colour, with a search and a level. |
| 📋 **SBOM** | The packages of the image, in the SPDX format, with each [release](https://github.com/Arcanexus/kube-power/releases). |
| ℹ **About** | The version on every page, and an About page with the links, the license and what the instance runs. |

<p align="center">
  <img src="docs/images/table.png" alt="Table view" width="49%">
  <img src="docs/images/nodes.png" alt="Nodes view" width="49%">
</p>

## Quick start

kube-power needs Argo CD 3.1 or later.

```sh
helm install kube-power oci://ghcr.io/arcanexus/charts/kube-power -n kube-power --create-namespace
kubectl -n kube-power get secret kube-power-auth -o jsonpath='{.data.admin\.password}' | base64 -d; echo
kubectl -n kube-power port-forward svc/kube-power 8080:80
```

Open <http://localhost:8080> and log in as `admin`. Before you stop anything, list the apps everything
depends on in `config.protected`, and if an app of apps manages your Applications, give it the
[`ignoreDifferences`](docs/recipes.md#app-of-apps) first. More in the [quick start](docs/quick-start.md) and
[installation](docs/installation.md).

## Documentation

The [wiki](https://github.com/Arcanexus/kube-power/wiki) is generated from [docs/](docs/README.md):

- [Quick start](docs/quick-start.md), [installation](docs/installation.md), [upgrading](docs/upgrading.md)
- [Clusters](docs/clusters.md), [stop and start](docs/recipes.md), [schedules](docs/schedules.md), [notifications](docs/notifications.md), [authentication](docs/authentication.md), [roles](docs/rbac.md), [security](docs/security.md), [metrics](docs/metrics.md)
- The [Cards](docs/ui-cards.md), [Table](docs/ui-table.md) and [Nodes](docs/ui-nodes.md) views
- [Configuration](docs/configuration.md), [chart values](docs/chart-values.md), [API](docs/api.md), [MCP](docs/mcp.md), [permissions](docs/permissions.md)
- [Troubleshooting](docs/troubleshooting.md), [development](docs/development.md)

The design is in [docs/superpowers/specs/2026-12-21-kube-power-design.md](docs/superpowers/specs/2026-12-21-kube-power-design.md).

## License

[Apache-2.0](LICENSE). kube-power adapts code from [kube-tower](https://github.com/Arcanexus/kube-tower), by the same author.
