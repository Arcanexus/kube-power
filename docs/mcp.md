# MCP

With the [Model Context Protocol](https://modelcontextprotocol.io), an AI such as Claude asks kube-power by itself: "what is off, and how much
memory does it free?", "turn immich off". kube-power serves it on `/mcp`, with the same rights as the [API](api.md).

## Turn it on

It is off by default, and needs the login and an [API key](authentication.md#api-keys), or [OAuth 2](#log-in-with-oauth-2):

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

The API tab of the [Administration page](ui-administration.md#api) shows the address and the command for Claude Code.

The address is `https://kube-power.example.com/mcp` (streamable HTTP), with the key in `X-API-Key` or `Authorization: Bearer`. For Claude Code:

```sh
claude mcp add --transport http kube-power https://kube-power.example.com/mcp --header "X-API-Key: $KEY"
```

Only an API key, or a login of [OAuth 2](#log-in-with-oauth-2), opens `/mcp`: neither the session of a browser, nor the password of an account, nor the anonymous role. A key in the address
is never read.

## Log in with OAuth 2

Some clients, such as claude.ai, take no API key: they send you to a login page. With `config.mcp.oauth`, it is the one of your
[single sign-on](authentication.md#single-sign-on-oidc), and the AI works in your name, with the role your groups give you.

Create a second client in the provider, not the one of the UI: public, with PKCE, and the addresses the client comes back to:
`https://claude.ai/api/mcp/auth_callback` for claude.ai, `http://localhost:3118/callback` for Claude Code (any free port). Then:

```yaml
config:
  mcp:
    enabled: true
    oauth:
      enabled: true
      clientId: kube-power-mcp
      issuer: https://authentik.example.com/application/o/kube-power-mcp/ # only when it is not the one of auth.oidc
      power: false # true: may also turn apps off and on
auth:
  url: https://kube-power.example.com/
  oidc:
    issuer: https://authentik.example.com/application/o/kube-power/
    adminGroups: [homelab-admins]
    defaultRole: "" # someone in none of the groups is refused
```

- **Claude Code**: `claude mcp add --transport http --client-id kube-power-mcp --callback-port 3118 kube-power https://kube-power.example.com/mcp`,
  then `/mcp` to log in.
- **claude.ai**: add a custom connector with the same address, and the client ID in its advanced settings. Its servers call kube-power and the
  provider themselves: both must be reachable from the internet (from `160.79.104.0/21` at least). Claude Code only needs your network.
- **Authentik**: each application has its own issuer, so `issuer` is needed. Give the provider a signing key (without one, its tokens are
  refused), and the scopes `openid`, `profile`, `email` and `offline_access`: without the last one, you log in again at each token, after 5 minutes
  by default.
- The Dex of the chart does not work with it: use an API key.

kube-power checks the signature of each token with the keys of the provider, its issuer, its date, and that it was made for `clientId`. These
tokens only open `/mcp`, not the API. Someone removed from a group keeps their role until their token ends. When the provider does not answer,
the logins kube-power cannot check get a 503, and the API keys go on.

## Tools

| Tool | What it says |
| --- | --- |
| `get_summary` | how many apps are on, off, busy or in error, and what the ones off free |
| `list_apps` | the apps, by `cluster`, `state` or `name` (a part of it) |
| `list_clusters` | each cluster, its capacity and whether it answers |
| `list_nodes` | the nodes of a `cluster` and their load |
| `list_schedules` | the [schedule rules](schedules.md) and their next runs |
| `get_history` | the last stops and starts, by `cluster`, `app` or `user` |
| `plan_action` | what turning an `app` of a `cluster` off (or on, when it is off) would do, and what refuses it now |
| `stop_app` | turns an `app` of a `cluster` off. Permission `power` |
| `start_app` | turns it back on. Permission `power` |

They answer what the API answers, without the empty values, for the [clusters of the role](rbac.md) only.

## Let it turn apps off and on

A key of the `readonly` role only reads: `stop_app` and `start_app` are not even in its list. To allow them, give the key a role with the
`power` permission, limited to some clusters if you want:

```yaml
auth:
  roles:
    ai-lab:
      permissions: [power]
      clusters: [lab]
  apiKeys:
    - name: claude
      role: ai-lab
      existingSecret: kube-power-claude
```

- What the UI refuses is refused here too: a [protected](recipes.md) app, a running job, an action already running. The AI gets the reason.
- An app of [`losesData`](configuration.md#apps-that-lose-data) is refused until the AI calls again with `confirm_data_loss`. It is told to ask
  you first, but kube-power cannot check that it did.
- Most clients ask you before they call a tool that is not read only. Keep that question for `stop_app`.
- With OAuth 2, set `power: true` in `config.mcp.oauth`: without it, even an administrator only reads through the AI.
- The history and the logs show the name of the key, or of the person followed by `(MCP)`.
