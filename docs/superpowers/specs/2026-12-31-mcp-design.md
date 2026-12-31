# MCP interface: let an AI look at the apps and turn them off and on

Status: proposed on 2026-12-31. The same day, Alex chose the approach (official SDK, inside kube-power) and asked for OAuth 2 next to the API
keys; merging this file approves the rest.

## Why

Alex asked for "une interface MCP, via api key". An assistant such as Claude Code can then answer "what is off, and how much memory does it
free?" or "turn immich off", without anyone writing calls to the API. The reading above is ours: the request does not say more.

## Goals

- One address, `/mcp`: nothing to install on the computer.
- Two ways in: an API key, or OAuth 2 with the identity provider that already logs people in.
- The role decides everything, as for the API: it gives the permissions and the clusters.
- An AI never gets more than the key, or the person, it acts for.

## Non-goals

- An authorization server in kube-power: it checks the tokens of the identity provider and never makes one.
- The Dex of the chart (`dex.enabled`) for MCP: later, if someone needs it. API keys work there.
- Making kube-power reachable from the Internet. That is a decision about the cluster, taken apart.
- Changing the configuration or the schedule rules, reading the logs, sending events, MCP resources or prompts.
- Any new Kubernetes permission.

## Approaches

| Approach | Verdict |
| --- | --- |
| **The official Python SDK (`mcp`) in kube-power (chosen by Alex)** | The SDK follows the protocol. 15 more packages, about 23 MB, and no arm/v7 wheel for `cryptography`, `cffi` and `rpds-py`. |
| The protocol written by hand, adapted from Versus | No dependency and every architecture, but each new version of the protocol is ours to follow. |
| A bridge on the computer that calls the API | Nothing changes in kube-power, but it is one more program to install on each computer. |

Checked with `mcp` 2.4.1 on 2026-12-31: it imports with Python 3.15.3, every wheel exists for amd64 and arm64, and its stateless mode
answers both a 2025-06-18 and a 2026-07-28 client from a FastAPI application, with the caller identified by a middleware.

## 1. The endpoint

- `config.mcp.enabled` (chart value, `false` by default) serves `/mcp`. Off, the path answers 404 and the SDK is not imported.
- Streamable HTTP, stateless, one JSON answer per request. No session to keep, so a restart of kube-power cuts nothing.
- `mcp.enabled` with `auth.enabled: false` stops kube-power at startup with a clear message: there would be nobody to check.

## 2. Who may call it

- An API key of `auth.apiKeys`, in `X-API-Key` or `Authorization: Bearer`, or an OAuth token (section 3). A session cookie, Basic auth and the
  anonymous role get a 401, for every HTTP method. A key or a token in the address is never read.
- `/mcp` needs its own rule in `web/login.py`. Today a POST it does not know needs every permission, and MCP only sends POST. The rule
  asks for a valid key or token; each tool then checks its own permission.
- The cross-site protection stays on for `/mcp`: a page in a browser cannot call it.

## 3. OAuth 2

kube-power is a *resource server*: the AI client sends the person to the identity provider of `auth.oidc` (Authentik here), gets a token, and
kube-power checks it at each request.

```yaml
config:
  mcp:
    enabled: true
    oauth:
      enabled: true
      clientId: kube-power-mcp   # a client of its own in the provider, public, with PKCE
      power: false               # true: these logins may also stop and start apps, when the role of the person allows it
```

- **Discovery.** `/.well-known/oauth-protected-resource/mcp` is open and names the provider; a 401 of `/mcp` points to it. Clients find the
  rest alone. The address in it comes from `auth.url`, which becomes mandatory.
- **Check of the token.** Signature with the published keys of the provider (JWKS), asymmetric algorithms only; issuer, expiry, and audience:
  only `clientId`. A token made for the UI or for another application is refused. The library (PyJWT) comes with the SDK.
- **Role.** From the groups, with the same rules as the login of the UI (`adminGroups`, `roleGroups`, `defaultRole`). Someone with no role is
  refused.
- **`power: false` by default.** Whoever logs in is often admin, as on Alex's cluster, and an AI would then get every right without
  anyone choosing it. Until it is `true`, an OAuth login only reads. An API key does not need this: its role is chosen for it.
- **Only on `/mcp`.** The API and the pages do not accept these tokens.
- **Actions** are recorded as `alex (MCP)`, to tell them from a click of the same person.
- A person removed from a group keeps the access until the token expires (5 minutes in the Authentik clients of Alex's cluster).

### Registering the clients

| Way | Verdict |
| --- | --- |
| **A client declared in the provider (recommended)** | Works with any provider. The client ID is typed once, in the connector or the command. |
| Dynamic registration (DCR) | Authentik has it since 2026.8, but its endpoint wants a token first and makes one application per registration: a client that registers alone cannot use it. |
| Client ID Metadata Documents | The way Claude prefers, but [Authentik does not have it yet](https://github.com/goauthentik/authentik/issues/27431). Nothing to change in kube-power the day it does, except accepting its audience. |

Redirect addresses of the client: `https://claude.ai/api/mcp/auth_callback` for claude.ai (web, desktop, mobile), and
`http://localhost:<port>/callback` for Claude Code, with a fixed port.

### To check first

PR 3 starts with a trial against a real Authentik: that its access tokens are signed JWTs with the client ID as audience and the groups inside.
If the groups are missing, kube-power reads them from the userinfo endpoint, as the login of the UI does.

### What claude.ai needs besides

claude.ai calls from the servers of Anthropic (160.79.104.0/21). Both kube-power and the provider must be reachable from there. OAuth
removes the need for the "Request headers" beta, not this one. Claude Code only needs to reach them from the computer.

## 4. The tools

| Tool | Parameters | Permission |
| --- | --- | --- |
| `get_summary` | | |
| `list_apps` | `cluster`, `state`, `name` (part of it), all optional | |
| `list_clusters` | | |
| `list_nodes` | `cluster` | |
| `list_schedules` | | |
| `get_history` | `cluster`, `app`, `user`, optional | |
| `plan_action` | `cluster`, `app`: what a stop or a start would do, and what blocks it | |
| `stop_app` | `cluster`, `app`, `confirm_data_loss` (`false`) | `power` |
| `start_app` | `cluster`, `app` | `power` |

- They return what the API returns, from the same functions: the API and MCP cannot drift apart.
- A caller without `power` does not see `stop_app` and `start_app` in the list, and calling them anyway is refused.
- A cluster the role does not see never appears, and naming it is refused as in the API.
- The tools say what they are (`readOnlyHint`, and `destructiveHint` on `stop_app`), so that a client can ask before it acts.
- A refusal (protected app, job running, action already running) comes back as a tool error with its reason: the AI can explain it.
- `stop_app` and `start_app` answer at once with `stopping` or `starting`; the AI follows with `list_apps`.
- An app of `losesData` is refused without `confirm_data_loss: true`. The error tells the AI to ask the person first. kube-power cannot
  check that it did: a key that must never stop anything gets `readonly`.
- The history, the logs and the Kubernetes Events carry the name of the key or of the person, as for the API.

## 5. The image

- amd64 and arm64: the SDK is in the image.
- arm/v7: the image stays, without the SDK. `mcp.enabled` there stops kube-power at startup with a message that says why. The Dockerfile
  leaves the package out for that architecture only.
- The Dockerfile deletes `attrs` today, with the asyncio client of `kubernetes`. The SDK needs it (through `jsonschema`): it stays.
- The CI starts the amd64 image with `mcp.enabled` and calls `/mcp`, since the unit tests do not see what the Dockerfile removes.

## 6. What people see

- Administration page, API tab: MCP and its OAuth on or off, its address, and the command for Claude Code.
- `docs/mcp.md` (setup, tools, a `readonly` and a `power` example), and the API, authentication, RBAC, chart values, installation and
  security pages. README, site, and the screenshot of the Administration page.

```sh
claude mcp add --transport http kube-power https://kube-power.example.com/mcp --header "X-API-Key: $KEY"
```

## Tests

Tests first. No key, bad key, expired key, session cookie, Basic auth and anonymous role; each tool with `readonly`, `power` and a role
limited to a cluster; tokens with a bad signature, issuer, audience, algorithm or date, or without a role; `power` on and off; a token refused
outside `/mcp`; the list of tools of each; protected app, running job, action already running, `losesData` with and without the
confirmation; both generations of clients; two keys at the same time (each call sees its own user); `mcp.enabled` without login or without
the SDK.

## Delivery

| PR | Content |
| --- | --- |
| 1 | Setting, chart, Dockerfile, endpoint, key, reading tools, CI check of the image |
| 2 | `plan_action`, `stop_app`, `start_app` |
| 3 | OAuth 2: metadata, check of the tokens, roles, trial with Authentik |
| 4 | Administration page, documentation, README, site, screenshot, version 1.3.0 |

Then, in `gitops-argocd`, a key `claude`. Its value must be in SSM `/kube-power/api-keys` before that PR is merged: without it the pod
does not start. The OAuth client of Authentik is one more blueprint in the same repository, and needs no secret.

## Left to Alex

The role of the `claude` key on the cluster: `readonly`, or `automation` to stop and start apps too. It changes nothing in kube-power and is
asked with the `gitops-argocd` PR. The same goes for `mcp.oauth.power`, and for opening `/mcp` to the servers of Anthropic.
