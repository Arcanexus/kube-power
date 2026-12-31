# MCP interface: let an AI look at the apps and turn them off and on

Status: proposed on 2026-12-31. Alex chose the approach (official SDK, inside kube-power) the same day; merging this file approves the rest.

## Why

Alex asked for "une interface MCP, via api key". An assistant such as Claude Code can then answer "what is off, and how much memory does it
free?" or "turn immich off", without anyone writing calls to the API. The reading above is ours: the request does not say more.

## Goals

- One address, `/mcp`, and one API key: nothing to install on the computer.
- The key decides everything, as for the API: its role gives the permissions and the clusters.
- An AI never gets more than a script with the same key.

## Non-goals

- OAuth, so the claude.ai connectors without the "Request headers" beta are not served.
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
- `mcp.enabled` with `auth.enabled: false` stops kube-power at startup with a clear message: there would be no key to check.

## 2. The key

- Only an API key of `auth.apiKeys` opens `/mcp`, in `X-API-Key` or `Authorization: Bearer`. A session cookie, Basic auth and the anonymous
  role get a 401, for every HTTP method. A key in the address is never read.
- `/mcp` needs its own rule in `web/login.py`. Today a POST it does not know needs every permission, and MCP only sends POST. The rule
  asks for a valid key; each tool then checks its own permission.
- The cross-site protection stays on for `/mcp`: a page in a browser cannot call it.

## 3. The tools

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
- A key without `power` does not see `stop_app` and `start_app` in the list, and calling them anyway is refused.
- A cluster the role does not see never appears, and naming it is refused as in the API.
- The tools say what they are (`readOnlyHint`, and `destructiveHint` on `stop_app`), so that a client can ask before it acts.
- A refusal (protected app, job running, action already running) comes back as a tool error with its reason: the AI can explain it.
- `stop_app` and `start_app` answer at once with `stopping` or `starting`; the AI follows with `list_apps`.
- An app of `losesData` is refused without `confirm_data_loss: true`. The error tells the AI to ask the person first. kube-power cannot
  check that it did: a key that must never stop anything gets `readonly`.
- The history, the logs and the Kubernetes Events carry the name of the key, as for the API.

## 4. The image

- amd64 and arm64: the SDK is in the image.
- arm/v7: the image stays, without the SDK. `mcp.enabled` there stops kube-power at startup with a message that says why. The Dockerfile
  leaves the package out for that architecture only.
- The Dockerfile deletes `attrs` today, with the asyncio client of `kubernetes`. The SDK needs it (through `jsonschema`): it stays.
- The CI starts the amd64 image with `mcp.enabled` and calls `/mcp`, since the unit tests do not see what the Dockerfile removes.

## 5. What people see

- Administration page, API tab: MCP on or off, its address, and the command for Claude Code.
- `docs/mcp.md` (setup, tools, a `readonly` and a `power` example), and the API, authentication, RBAC, chart values, installation and
  security pages. README, site, and the screenshot of the Administration page.

```sh
claude mcp add --transport http kube-power https://kube-power.example.com/mcp --header "X-API-Key: $KEY"
```

## Tests

Tests first. No key, bad key, expired key, session cookie, Basic auth and anonymous role; each tool with `readonly`, `power` and a role
limited to a cluster; the list of tools of each; protected app, running job, action already running, `losesData` with and without the
confirmation; both generations of clients; two keys at the same time (each call sees its own user); `mcp.enabled` without login or without
the SDK.

## Delivery

| PR | Content |
| --- | --- |
| 1 | Setting, chart, Dockerfile, endpoint, key, reading tools, CI check of the image |
| 2 | `plan_action`, `stop_app`, `start_app` |
| 3 | Administration page, documentation, README, site, screenshot, version 1.3.0 |

Then, in `gitops-argocd`, a key `claude`. Its value must be in SSM `/kube-power/api-keys` before that PR is merged: without it the pod
does not start.

## Left to Alex

The role of the `claude` key on the cluster: `readonly`, or `automation` to stop and start apps too. It changes nothing in kube-power and is
asked with the `gitops-argocd` PR.
