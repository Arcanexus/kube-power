# Administration page

In the user menu: what this kube-power is configured with, and its logs. The Settings, Clusters and API tabs need the `settings`
[permission](rbac.md), the Logs tab needs `logs`; `admin` has both. The page only shows: the configuration is changed in the values of the chart, see [configuration](configuration.md).

## Settings

![Settings](images/administration.png)

- Every setting in use, one table per section, with the names of the [configuration](configuration.md). What is not set shows its default.
- The values that differ from the defaults of kube-power are highlighted. Some come from the defaults of the chart, which turns the login on for
  example.
- What kube-power adds by itself is there too: `argocd` and `kube-power` in the protected apps, the namespaces of Argo CD and its own.
- The whole configuration as YAML is at the bottom of the page.

**Secrets are never shown.** Passwords, API keys and tokens are not in the configuration, only the file or the environment variable they are
read from. What could be one is replaced by `••••••`: the URL, the topic and the chat of the [notification targets](notifications.md), the client
ID of the SSO, the values of the headers sent to Prometheus, the user, the password and the parameters of any URL.

The tab shows the configuration of the whole instance: a role with `settings` that is limited to some clusters also reads there the names of the
others (rules, overrides, roles).

## Clusters

![Clusters](images/administration-clusters.png)

Every declared cluster your role sees: its API server and where it comes from (its own cluster, a Secret or an Argo CD Secret), whether it
answers now or the error, its Kubernetes version when kube-power started, its apps, its Argo CD and its Prometheus. A Secret that cannot be read
or used is listed with the reason. See [clusters](clusters.md).

## API

![API](images/administration-api.png)

The link to the [API](api.md) reference and, with the login on, the keys of `auth.apiKeys`: name, role, expiration, and whether each one is
**valid**, **expired**, in the **wrong format** or its **key missing**, never the key itself. See [authentication](authentication.md).

Then the [MCP server](mcp.md): whether it is on, its address, whether OAuth 2 is on and only reads, and the command that adds it to Claude Code.

## Logs

![Logs](images/administration-logs.png)

The last 2000 lines since kube-power started, live, in the time zone of the browser. A colour for each level, warnings and errors on a coloured
line, and in the text the apps and clusters, the users and the result of an action each have theirs. An error opens on its details.

Search as you type, choose the lowest level, or pause to read; the list stays where it is while you are not at its end.

| Level | What is written |
| --- | --- |
| `ERROR` | what kube-power could not do and did not expect, with the details |
| `WARNING` | a stop or a start that failed, was refused or was interrupted, a rule that gives up, a notification not sent, a cluster, a Prometheus or a metrics-server that does not answer (once, not at each try), a refused login or request |
| `INFO` | the start and what is configured, the apps read on each cluster, each stop and start (who asked, the result, how long), the rules when they are due, the notifications sent, who logs in, what answers again |
| `DEBUG` | each step of a stop or a start, each request that changes something |

`logs.level` says from which level the lines are written, `INFO` by default: with `DEBUG`, the tab offers it too. The same lines are in
`kubectl logs`, as JSON, or in colour with `logs.format: text` ([configuration](configuration.md)), and in the [API](api.md) (`GET /api/logs`).

A role limited to some clusters only gets the lines about one of them. No line has a password, a token or the URL of a notification target.
