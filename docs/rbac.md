# RBAC: roles and permissions

Who may do what in kube-power, exactly like in kube-tower: users (local accounts, API keys, OIDC users)
get **roles**, each role gives **permissions** (the actions it may run) and, optionally, the **clusters**
its users see. (The Kubernetes permissions kube-power itself uses on your clusters are in
`deploy/remote-cluster-rbac.yaml` and the chart.)

## Permissions

Looking at the apps, the clusters, the nodes and the history needs no permission, only a login.
Everything that changes something needs one:

| Permission | Allows |
| --- | --- |
| `power` | turn an app off and on, retry an interrupted action (`POST /api/clusters/{cluster}/apps/{app}/stop` and `/start`, `stop_app` and `start_app` of [MCP](mcp.md)) |
| `profiles` | reserved for the profiles of a later version (named groups of apps) |
| `logs` | the Logs tab of the [Administration page](ui-administration.md#logs) and `/api/logs` |
| `settings` | the [Administration page](ui-administration.md); the notification targets on the About page, and their test |

Any other request that changes something needs every permission (`admin`).

## Built-in roles

| Role | Permissions |
| --- | --- |
| `readonly` | none: sees everything, turns nothing off or on |
| `admin` | all of them (`*`) |

## Your own roles

Define more roles in `auth.roles`, with a list of permissions (`*` gives them all) and, optionally,
the clusters their users see:

```yaml
auth:
  roles:
    lab-ops:
      permissions: [power]
      clusters: ["lab", "lab-*"]    # names or patterns; empty or left out: every cluster
    support:
      permissions: [logs]
```

A user with several roles gets the permissions and the clusters of all of them; a role without
`clusters` (`readonly` and `admin` included) shows every cluster. A role name must not be `readonly`
or `admin`, and an unknown permission stops kube-power at startup with the list of the valid ones.

## Giving the roles

### Local accounts

```yaml
auth:
  users:
    - name: bob
      role: lab-ops                  # readonly, admin or a role of auth.roles
      existingSecret: kube-power-bob
```

### API keys

Each [API key](authentication.md#api-keys) has one role, which gives what scripts and dashboards may do
with it and the clusters they see:

```yaml
auth:
  apiKeys:
    - name: ci
      role: lab-ops                  # readonly, admin or a role of auth.roles
      existingSecret: kube-power-ci
```

A change of role applies to the open sessions at once (see [local accounts](authentication.md#local-accounts)).

### OIDC groups

```yaml
auth:
  oidc:
    adminGroups: [kube-power-admins]   # admin
    readonlyGroups: []                 # readonly
    roleGroups:                        # any role, built-in or of auth.roles
      lab-ops: [k8s-lab-team]
      support: [support]
    defaultRole: readonly              # users in none of these groups; "" refuses them
```

A user gets every role whose groups they are in, else `defaultRole`. The roles are decided at login:
a change of groups applies at the next login. With the Dex of the chart, the groups are the ones Dex
sends (see [Dex of the chart](authentication.md#dex-of-the-chart)); with Authentik, Keycloak or
another provider, the `groups` claim of the ID token.

### Visitors who are not logged in

`auth.anonymousRole: readonly` (or a role of `auth.roles`, not `admin`) lets everyone use kube-power
with that role without logging in, see [visitors who are not logged in](authentication.md#visitors-who-are-not-logged-in).

## Clusters of a role

A role limited to some clusters only ever shows those: the apps of the other clusters are not in the
pages, in `GET /api/apps`, `GET /api/clusters`, `GET /api/history` or in the live events
(`GET /api/events`), and every request naming another cluster (its nodes, the plan of one of its apps,
a stop or a start) answers `403`, whether that cluster exists or not.

```yaml
auth:
  roles:
    lab-ops:
      permissions: [power]
      clusters: [lab]
```

With this role, `POST /api/clusters/k3s/apps/immich/stop` answers `403` and `k3s` never appears.

## In the UI and the API

Without the `power` permission, the switches are greyed out with the reason in their tooltip. The API
answers `403` with the permission missing, for example `{"detail": "permission power needed"}`. Each
request that changes something is logged with its user and role, for example
`alice (admin): POST /api/clusters/k3s/apps/immich/stop`, and every refusal too:
`bob (readonly) not allowed to POST /api/clusters/k3s/apps/immich/stop: permission power needed`.

## Settings

```yaml
auth:
  roles:
    lab-ops:
      permissions: [power]          # power, profiles, logs, settings, or *
      clusters: [lab]               # fnmatch patterns; empty: every cluster
```
