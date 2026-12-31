# MCP

With the [Model Context Protocol](https://modelcontextprotocol.io), an AI such as Claude asks kube-power by itself: "what is off, and how much
memory does it free?". kube-power serves it on `/mcp`, with the same rights as the [API](api.md).

## Turn it on

It is off by default, and needs the login and an [API key](authentication.md#api-keys):

```yaml
config:
  mcp:
    enabled: true
auth:
  apiKeys:
    - name: claude
      role: readonly
      existingSecret: kube-power-claude
```

```sh
kubectl -n kube-power create secret generic kube-power-claude --from-literal=apiKey="kp_$(openssl rand -hex 32)"
```

The amd64 and arm64 images have it. On arm/v7, kube-power refuses to start with `mcp.enabled`: some of its dependencies do not exist there.
It takes about 45 MiB more memory: raise `resources.limits.memory` (256Mi by default) if the pod is already close to it.

## Connect a client

The address is `https://kube-power.example.com/mcp` (streamable HTTP), with the key in `X-API-Key` or `Authorization: Bearer`. For Claude Code:

```sh
claude mcp add --transport http kube-power https://kube-power.example.com/mcp --header "X-API-Key: $KEY"
```

Only an API key opens `/mcp`: neither the session of a browser, nor the password of an account, nor the anonymous role. A key in the address
is never read.

## Tools

| Tool | What it says |
| --- | --- |
| `get_summary` | how many apps are on, off, busy or in error, and what the ones off free |
| `list_apps` | the apps, by `cluster`, `state` or `name` (a part of it) |
| `list_clusters` | each cluster, its capacity and whether it answers |
| `list_nodes` | the nodes of a `cluster` and their load |
| `list_schedules` | the [schedule rules](schedules.md) and their next runs |
| `get_history` | the last stops and starts, by `cluster`, `app` or `user` |

They answer what the API answers, without the empty values, for the [clusters of the role](rbac.md) only.
