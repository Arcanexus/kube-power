# API

Everything the pages show is also available as JSON, for scripts and home dashboards. The interactive
OpenAPI documentation is served by kube-power itself on `/api/docs` (the browser needs to reach `cdn.jsdelivr.net` for Swagger UI). CPU is in cores, memory in bytes,
dates in UTC (`2026-12-21T10:00:00Z`).

An AI reads the same data, and stops and starts the apps, through the [MCP server](mcp.md) on `/mcp`.

## Endpoints

| Endpoint | Description |
| --- | --- |
| `GET /api/apps?cluster=…` | The apps of the clusters you see (`cluster` optional), see [below](#apps) |
| `GET /api/clusters` | Each cluster you see: `name`, `reachable`, `error`, allocatable and requested CPU and memory of its nodes (`cpuAlloc`, `memAlloc`, `cpuReq`, `memReq`), and what its apps that are off free (`freedCpu`, `freedMem`) |
| `GET /api/summary` | The counts of the clusters you see, for a [home dashboard](#home-dashboard) |
| `GET /api/clusters/{cluster}/nodes` | Its nodes: `name`, `pool`, `cpuAlloc`, `memAlloc`, `cpuReq`, `memReq`, the memory requests per app (`blocks`); what is really used, `null` when not measured: `cpuUsed`, `memUsed`, and per app `usedBlocks`; the whole memory `memCapacity`; `loaded` (more than 80 % of the CPU or memory used, or requested when not measured); `schedulable` (`false`: cordoned, or a taint keeps new pods away) |
| `GET /api/clusters/{cluster}/apps/{app}/plan` | What a click does (stop for an app that runs, start for an app that is off): `steps` (`action`, `target`, `value`), `freedCpu`, `freedMem` and the `blockers` that refuse it now |
| `POST /api/clusters/{cluster}/apps/{app}/stop` | Turn the app off: `202 {"state": "stopping"}`; the progress comes through the events |
| `POST /api/clusters/{cluster}/apps/{app}/start` | Turn it back on: `202 {"state": "starting"}` |
| `POST /api/notifications/test` | Send a test to every [notification target](notifications.md): `name`, `type`, `ok` and `error` of each. Permission `settings`; `409` without a target |
| `GET /api/events` | Live states, as [Server-Sent Events](#live-events) |
| `GET /api/history?cluster=…&app=…&user=…` | The last actions (100 by default), newest first: `at`, `cluster`, `app`, `action`, `user`, `result`, `durationS`, `reason` (why a schedule rule gave up, with `result` `skipped`) |
| `GET /api/logs?level=…&after=…` | The last log lines, oldest first: `seq`, `time`, `level`, `source`, `message`, and `cluster`, `app`, `user`, `exc` when the line has them. From a level up (`INFO`…), after a `seq` already read. Permission `logs` |
| `GET /api/schedules` | The [schedule rules](schedules.md) that act on an app you see: `name`, `action`, `cron` or `at` (UTC, for a rule that runs once), `until` (empty without an end), `done` (a date that is over), `timezone`, `force`, `paused`, the `apps` (`cluster`, `name`), its `next` three starts, and the `runs`: the next three times with their `action` and `at`, ends included |
| `GET /healthz` | Liveness |
| `GET /readyz` | 200 once every cluster had one successful list of its Applications, 503 before |
| `GET /api/docs` | Interactive OpenAPI documentation |

### Stop and start

A stop or a start answers at once with `202`, and runs in the background. It is refused with:

- `409 {"error": "…"}` when the app has no switch (protected, or with a DaemonSet or an HPA), when an
  action already runs for it (`an action is already running`), or when an operator recipe blocks it
  (`1 job running`);
- `403` without the `power` permission, or for a cluster your role does not see;
- `404` for an unknown cluster or app.

An app left `interrupted` by a restart of kube-power in the middle of an action says which action
`retry` replays (`stop` or `start`): send that request again to finish it.

### Apps

```json
{
  "cluster": "k3s", "name": "immich", "namespace": "argocd",
  "kind": "simple", "state": "off", "reason": "", "retry": "",
  "by": "alex", "at": "2026-12-21T10:00:00Z", "error": "", "category": "photos",
  "argocdUrl": "https://argocd.example.com/applications/argocd/immich",
  "ingressUrl": "https://photos.example.com/", "pendingCommits": 0, "losesData": false,
  "resources": {"cpuRequest": 0.6, "memRequest": 2147483648, "cpuUsed": null, "podsReady": 0, "podsExpected": 0, "...": "…"}
}
```

`kind` is `simple`, `operator`, `protected` or `unstoppable` (`reason` says why); `state` is `on`,
`stopping`, `off`, `starting`, `error` or `interrupted`. `argocdUrl` is empty when the cluster has no
`argocd.url`. `losesData` is `true` for the apps of [`losesData`](configuration.md#apps-that-lose-data). Used and peak values are `null` when metrics-server or Prometheus do not answer.

### Home dashboard

`GET /api/summary` gives everything in one flat object, limited to the clusters the caller sees:

```json
{"apps": 42, "on": 35, "off": 5, "busy": 1, "interrupted": 0, "error": 1,
 "freedMem": 6442450944, "freedCpu": 2.5, "clusters": 2, "clustersUnreachable": 0}
```

`busy` counts the apps that are stopping or starting; `freedMem` (bytes) and `freedCpu` (cores) are what the apps that are off reserve
when they run. With [Homepage](https://gethomepage.dev/widgets/services/customapi/) and an [API key](authentication.md#api-keys)
of the `readonly` role:

```yaml
- kube-power:
    href: https://kube-power.example.com/
    widget:
      type: customapi
      url: http://kube-power.kube-power.svc/api/summary
      headers:
        X-API-Key: "{{HOMEPAGE_VAR_KUBE_POWER_API_KEY}}"
      mappings:
        - field: off
          label: Off
          format: number
        - field: error
          label: In error
          format: number
        - field: freedMem
          label: Freed
          format: bytes
```

### Live events

`GET /api/events` is a `text/event-stream`: one `event: state` each time an app of a cluster you see
changes state, and `event: removed` when an Application goes away. A comment line (`: ping`) is sent
every 15 seconds so that proxies keep the connection open.

```text
event: state
data: {"type": "state", "cluster": "k3s", "app": "immich", "state": "stopping", "by": "alex", "at": "2026-12-21T10:00:00Z", "error": ""}
```

Only the states are live; the pod and job counts are read every 30 seconds and when an action ends (fetch `/api/apps` again).

## Authentication

With the login on (the default), the API needs a session, an [API key](authentication.md#api-keys)
(`X-API-Key: <key>` or `Authorization: Bearer <key>`) or the Basic auth of a local account: `GET` for every
role, stop and start for the roles with the `power` permission (see [RBAC](rbac.md)). A role limited to
some clusters only gets those, in every answer and in the events. `/healthz` and `/readyz` stay open.

Requests that change something are refused with a 403 when a browser says they come from another site
(`Sec-Fetch-Site`, else `Origin` compared with the host, or `X-Forwarded-Host` behind a proxy): a page on
another site cannot turn your apps off through the browser of someone who can reach kube-power. The UI
itself and clients that are not browsers (curl, scripts) are not affected.

```sh
curl -H "X-API-Key: $KEY" https://kube-power.example.com/api/apps?cluster=k3s
curl -H "X-API-Key: $KEY" -X POST https://kube-power.example.com/api/clusters/k3s/apps/immich/stop
curl -N -H "X-API-Key: $KEY" https://kube-power.example.com/api/events
```
