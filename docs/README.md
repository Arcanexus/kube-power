# kube-power documentation

kube-power turns Argo CD applications off and on, by hand or on a schedule, to free CPU and memory on Kubernetes clusters,
without ever deleting data. Stopping an app pauses its Argo CD auto-sync and scales its workloads to 0,
saving their replicas on them; starting puts everything back and turns auto-sync on again.

![Cards view](images/cards.png)

## Getting started

- [Quick start](quick-start.md): kube-power running in five minutes
- [Installation](installation.md): the Helm chart, the ingress, login, the protected apps
- [Upgrading](upgrading.md)

## Configure

- [Clusters](clusters.md): the cluster kube-power runs in and remote ones, where the Applications live
- [Stop and start](recipes.md): what each kind of app goes through, operator recipes, app of apps
- [Schedules](schedules.md): turn apps off and on at given times
- [Notifications](notifications.md): a message when a stop or a start fails (ntfy, Discord, Telegram, webhook)
- [Authentication](authentication.md) and [roles](rbac.md)
- [Security](security.md): what kube-power can and cannot do
- [Metrics](metrics.md)

## Use the UI

- [Cards view](ui-cards.md) (the default), [Table view](ui-table.md), [Nodes view](ui-nodes.md)
- [Administration page](ui-administration.md): the configuration in use, the clusters, the API keys, the logs

## Reference

- [Configuration](configuration.md): every setting
- [Chart values](chart-values.md)
- [API](api.md)
- [MCP](mcp.md): let an AI such as Claude look at the apps, and turn them off and on
- [Permissions](permissions.md): the Kubernetes permissions kube-power uses, one by one

## Help

- [Troubleshooting](troubleshooting.md)
- [Development](development.md)
