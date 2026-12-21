# kube-power v1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A web app that turns Argo CD applications off and on by hand, on several Kubernetes clusters, to free CPU and memory, without fighting Argo CD's self-heal and without ever deleting data.

**Architecture:** One stateless Python pod (FastAPI + Jinja, no CSS framework), organised and released exactly like kube-tower. Stopping an app pauses its Argo CD auto-sync (`spec.syncPolicy.automated.enabled: false`), scales its workloads to 0 and stores the previous values in `power.arcanexus.com/*` annotations; starting restores them and re-enables auto-sync. Kubernetes watches feed an in-memory state cache that pushes on/off/in-progress changes to browsers over Server-Sent Events.

**Tech Stack:** Python 3.15 (same base image as kube-tower), FastAPI, uvicorn, Jinja2, kubernetes client, httpx (Prometheus, OIDC), prometheus-client, PyYAML; pytest + pytest-asyncio + pytest-cov, ruff; Helm 3; GitHub Actions (Buildx/QEMU, kind).

**Spec:** design doc https://claude.ai/artifact/NU54CihjTYDH8SX8bU4sVw and UX/UI doc https://claude.ai/artifact/BKByr2qtAyEi36WDZZMmHN (mockups: https://claude.ai/artifact/SM1xxnhsfMU2n4sVkEimf8). Reference implementation for everything "like kube-tower": https://github.com/Arcanexus/kube-tower (Apache-2.0, same owner): code is copied and adapted, never imported (see Global Constraints).

## Global Constraints

- Same principles and configuration formats as kube-tower: one YAML file with camelCase keys (`clusters`, `auth`, `prometheus`, durations like `5m`), environment overrides the same way, cluster Secrets in the Argo CD format or `kubeconfig`, chart values shaped like kube-tower's (`clusters[].existingSecret`, `auth.*`, `ingress`, `networkPolicy`, `serviceMonitor`). Where kube-tower has a key for the same thing, kube-power uses the same name.
- Stateless like kube-tower: no database, no volume, no Redis; any pod can restart at any time. The only things kube-power writes are in the clusters themselves: `power.arcanexus.com/*` annotations, the auth Secret `kube-power-auth`, the history ConfigMap and Kubernetes Events. Sessions are signed cookies.
- Fully independent of kube-tower: kube-tower code is copied and adapted into `kube_power`, never imported or installed; no shared image, chart, Secret, ConfigMap, namespace, cookie or API call; kube-power runs on a cluster where kube-tower is absent.
- Name `kube-power` everywhere: package `kube_power`, image `ghcr.io/arcanexus/kube-power`, chart `oci://ghcr.io/arcanexus/charts/kube-power`, annotations and labels `power.arcanexus.com/*`, metrics `kube_power_*`.
- Never delete anything in a cluster: the ClusterRole has no `delete` or `create` verb on workloads; PVCs, Secrets, Services, Ingresses are never touched.
- One version for app, image and chart: `pyproject.toml` version = `Chart.yaml` `version` = `appVersion`; release = tag `vX.Y.Z` (or `vX.Y.Z-rc.N`) on main.
- Every PR updates `CHANGELOG.md` `[Unreleased]`, `docs/` when behavior changes, the chart and `docs/chart-values.md` when values change.
- Coverage threshold 90 % (`fail_under = 90`), ruff line length 130, Python version and ruff target the same as kube-tower (`pyproject.toml`, Dockerfile).
- Default protected apps: `root, argocd, authentik, external-secrets, certmanager, nfs-csi-driver, kube-prometheus-stack, kured, descheduler, tinyauth, oauth2-proxy, technitiumdns, tailscale, wireguard, kube-power`; monitoring, homepage and uptimekuma are NOT protected.
- Timeouts: stop 5 min, start 10 min; history 100 entries in ConfigMap `kube-power-history`.
- Real time (SSE) is only for the app state (on, stopping, off, starting, error, interrupted); pod/job counts refresh every 30 s and on each state change; metrics-server every 15 s; Prometheus every 5 min.
- UI: Cards is the default view (`?view=cards|table|nodes`, remembered in localStorage); explicit icons (inline SVG sprite, Lucide-style strokes, shipped in the image, no CDN) with `aria-label` and `title` everywhere text is not needed; the stop confirmation keeps full sentences and names the app on its button; WCAG 2.2 AA, 44 px touch targets, `prefers-reduced-motion`.
- Each app links to `<argocd.url>/applications/<argocd namespace>/<app name>` when the cluster has `argocd.url`.
- Auth exactly like kube-tower (`auth.*` settings): built-in `admin` with a generated password in Secret `kube-power-auth`, local accounts, OIDC, optional Dex from the chart, API keys `kp_` + 32–256 random characters with role and expiry, Basic auth; roles `readonly` and `admin` plus custom roles with `permissions` and `clusters` patterns. Permissions: `power`, `profiles`, `logs`, `settings`.
- Metrics on their own port 9090, never on the ingress.

## Review Focus

1. A chart that does not set `replicas` (Argo cannot restore it): start must restore the annotated value, not leave 0 and not default to 1. Test in Task 5.
2. A workload already at 0 replicas or a CronJob already suspended before stop: start must bring back exactly 0 / suspended. Test in Task 5.
3. kube-power restarting in the middle of a stop or start: the app shows `interrupted`, and Retry finishes the job without double-scaling or losing the saved replicas. Test in Task 6.
4. A user whose role only covers cluster `lab` calling `POST /api/clusters/k3s/apps/immich/stop`: 403, and `k3s` never appears in their `GET /api/apps` or SSE stream. Test in Task 10.
5. The root app-of-apps re-applying an Application while it is paused: auto-sync must stay disabled (root `ignoreDifferences` + `RespectIgnoreDifferences=true`). Checked in the e2e of Task 13 (root-like parent Application in kind), documented in Task 15.

---

## File structure

```
src/kube_power/
  __init__.py            version
  main.py                entrypoint: settings, registry, watchers, web app, metrics server
  config.py              settings dataclasses + load_settings (ported/trimmed from kube-tower)
  clusters.py            ClusterRegistry (ported) + ArgocdLocation per cluster
  auth.py, oidc.py       ported from kube-tower
  logger.py              JSON logs (ported)
  model.py               App, Workload, AppKind, AppState, Resources dataclasses
  classify.py            pure: kind of an app, stop plan, start plan, blockers
  annotations.py         pure: names and (de)serialisation of power.arcanexus.com/* values
  power.py               PowerExecutor: runs a plan step by step against a KubeOps
  kubeops.py             KubeOps protocol + KubernetesOps (real client) + FakeOps (tests)
  inventory.py           builds App objects from Applications, workloads, pods per cluster
  resources.py           requests/limits sums, metrics-server, Prometheus client
  state.py               StateCache + EventHub (SSE fan-out), watch loops, 30 s refresher
  history.py             History (ConfigMap ring buffer) + Kubernetes Events
  metrics.py             Prometheus metrics on port 9090
  web/app.py             FastAPI factory, static, templates
  web/api.py             JSON API + SSE
  web/login.py, web/csrf.py, web/dex.py   ported
  web/ui.py              page routes (cards, table, nodes, history, login)
  web/templates/*.html   base, cards, table, nodes, _app_detail, _confirm, history, login
  web/static/            kube-power.css, kube-power.js, icons.svg, logo.svg, favicon.svg
tests/                   one test file per module, conftest with FakeOps fixtures
charts/kube-power/       Chart.yaml, values.yaml, templates (deployment, service, ingress, rbac,
                         serviceaccount, configmap, cluster-secrets, networkpolicy, servicemonitor, dex)
deploy/remote-cluster-rbac.yaml, deploy/cluster-secret.example.yaml
.github/workflows/       tests, e2e, docker-publish, helm-publish, release, pages, wiki
.github/scripts/         release.py, docs_to_wiki.py (ported)
.github/dependabot.yml, CODEOWNERS, ISSUE_TEMPLATE/, PULL_REQUEST_TEMPLATE.md, badges/
docs/ (wiki source), site/ (GitHub Pages), Dockerfile, pyproject.toml, src/requirements.txt,
tests/requirements.txt, README.md, CHANGELOG.md, CONTRIBUTING.md, SECURITY.md, CODE_OF_CONDUCT.md, CLAUDE.md
```

---

### Task 1: Project skeleton and test pipeline

**Files:**
- Create: `pyproject.toml`, `src/requirements.txt`, `tests/requirements.txt`, `src/kube_power/__init__.py`, `src/kube_power/logger.py`, `tests/test_version.py`, `.github/workflows/tests.yml`, `.github/dependabot.yml`, `.github/CODEOWNERS` (`* @nex84`), `.github/PULL_REQUEST_TEMPLATE.md`, `.github/ISSUE_TEMPLATE/` (bug, feature), `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `CLAUDE.md`, `README.md` (title, one line, badges), `.gitignore`

**Interfaces:**
- Produces: `kube_power.__version__: str` (read from package metadata, fallback `"0.0.0-dev"`); `logger.setup(level: str) -> None`, `logger.get(name: str) -> logging.Logger` emitting one JSON object per line.

- [ ] **Step 1:** Copy kube-tower's `pyproject.toml` tool sections, replacing `kube_tower` → `kube_power`, `version = "0.1.0"`, description "Turn Argo CD applications off and on to free Kubernetes cluster resources".
- [ ] **Step 2: Failing test** `tests/test_version.py::test_version_matches_pyproject` asserts `kube_power.__version__ == tomllib.load(pyproject)["project"]["version"]`, and `test_json_logs` asserts a `logger.get("x").info("hi", extra={"app": "a"})` line parses as JSON with `msg == "hi"` and `app == "a"`.
- [ ] **Step 3:** Run `pytest tests/test_version.py -v` → FAIL (module missing). Implement `__init__.py` and port `logger.py` from kube-tower.
- [ ] **Step 4:** Run `pytest -q` → PASS; `ruff format --check . && ruff check .` → clean.
- [ ] **Step 5:** `tests.yml`: jobs `python` (setup-python from Dockerfile's version, `pip install -r src/requirements.txt -r tests/requirements.txt`, ruff, pytest with coverage, coverage badge to `.github/badges/coverage.json` on main like kube-tower) and `helm` (added in Task 12; leave a placeholder-free job list until then). `dependabot.yml`: `pip`, `docker`, `github-actions`, weekly, directory `/`.
- [ ] **Step 6:** `CLAUDE.md`: working rules (never delete in clusters, anti-goals list from the spec, every-PR checklist from Global Constraints, checks command `ruff format --check . && ruff check . && pytest && helm lint charts/kube-power`).
- [ ] **Step 7: Commit** `[ADD] Project skeleton, tests pipeline and Dependabot`.

### Task 2: Settings

**Files:**
- Create: `src/kube_power/config.py`, `tests/test_config.py`, `tests/data/config-full.yaml`

**Interfaces:**
- Consumes: kube-tower `config.py` (`parse_duration`, `_build`, `_camel_to_snake`, `ClustersSettings`, `PrometheusSettings`, `RoleSettings`, `LocalUser`, `ApiKey`, `OidcSettings`, `AuthSettings`, `check_roles`, `check_auth`) ported with `PERMISSIONS = ("power", "profiles", "logs", "settings")` and API key prefix `kp_`.
- Produces:
  - `@dataclass OperatorRecipe(operator_kind: str = "Deployment", operator_namespace: str = "", operator_selector: str = "", namespaces: list[str], block_if_pods: str = "")`
  - `@dataclass ArgocdSettings(namespace: str = "argocd", url: str = "", cluster: str = "")` (`cluster` empty = Applications live in the same cluster)
  - `@dataclass ClusterSettings` (ported `ClustersSettings` + `argocd: ArgocdSettings`, `prometheus_url: str = ""`, `prometheus_secret: str = ""`, per-cluster overrides by name in `clusters.overrides: dict[str, ...]`)
  - `@dataclass Timeouts(stop: int = 300, start: int = 600)`
  - `@dataclass Settings(protected: list[str], operators: dict[str, OperatorRecipe], timeouts: Timeouts, history_size: int = 100, clusters: ..., auth: AuthSettings, logs: ...)`
  - `load_settings(path: str | None = None) -> Settings` (env `KUBE_POWER_CONFIG`, default `/etc/kube-power/config.yaml`; missing file = defaults)

- [ ] **Step 1: Failing tests:** `test_same_keys_as_kube_tower` (the `clusters` and `auth` sections of kube-tower's documented example config load unchanged, apart from kube-tower-only keys, which are rejected with a message naming them), `test_defaults` (protected list equals the Global Constraints list exactly; `timeouts.stop == 300`, `timeouts.start == 600`; `history_size == 100`), `test_full_file` (loads `config-full.yaml` with the Ascender recipe from the spec: `operators["ascender"].namespaces == ["ascender"]`, `block_if_pods == "ansible-awx-job-id"`, durations `"5m"` → 300), `test_unknown_permission_rejected` (role with `permissions: [scan]` → `ValueError` naming `scan`), `test_api_key_prefix` (key `kt_...` rejected, `kp_` + 32 chars accepted).
- [ ] **Step 2:** Run → FAIL. Port and trim kube-tower's config (drop images, helm, trivy, registries, git, internal, redis, resources sections).
- [ ] **Step 3:** Run `pytest tests/test_config.py -v` → PASS. **Commit** `[ADD] Settings`.

### Task 3: Clusters and where their Applications live

**Files:**
- Create: `src/kube_power/clusters.py`, `tests/test_clusters.py`, `deploy/cluster-secret.example.yaml`, `deploy/remote-cluster-rbac.yaml`

**Interfaces:**
- Consumes: `ClusterSettings` (Task 2); kube-tower `clusters.py` (`Cluster`, `api_client_from_argocd_config`, `api_client_from_kubeconfig`, `check_kubeconfig`, `cluster_from_secret`, `ClusterRegistry`) ported.
- Produces: `Cluster` gains `argocd: ArgocdSettings` and `prometheus_url: str`; `ClusterRegistry.clusters() -> list[Cluster]` (local first, named `clusters.localName`, default `in-cluster`); `ClusterRegistry.argocd_client(cluster: Cluster) -> tuple[ApiClient, str]` returns the client and namespace holding that cluster's Applications; `application_selector(cluster: Cluster) -> Callable[[dict], bool]` true when an Application targets this cluster (local Argo: all; central Argo: `spec.destination.server == cluster.server` or `spec.destination.name == cluster.name`).

- [ ] **Step 1: Failing tests:** port kube-tower's `test_clusters.py` cases for Secret and kubeconfig parsing; add `test_local_argocd_selects_all`, `test_central_argocd_filters_by_destination` (Applications with `destination.server` A and B, cluster server A → only A kept; `destination.name` match also kept), `test_argocd_client_uses_named_cluster` (`argocd.cluster: hub` → client of the `hub` cluster, namespace from settings).
- [ ] **Step 2:** Run → FAIL; port and extend; run → PASS.
- [ ] **Step 3:** `deploy/remote-cluster-rbac.yaml`: ServiceAccount `kube-power-operator` in ns `kube-power`, token Secret, ClusterRole with exactly the verbs of Task 12's ClusterRole. **Commit** `[ADD] Cluster registry with Argo CD location`.

### Task 4: Model and classification (pure)

**Files:**
- Create: `src/kube_power/model.py`, `src/kube_power/annotations.py`, `src/kube_power/classify.py`, `tests/test_classify.py`, `tests/test_annotations.py`

**Interfaces:**
- Produces:
  - `class AppKind(StrEnum): SIMPLE, OPERATOR, PROTECTED, UNSTOPPABLE`
  - `class AppState(StrEnum): ON, STOPPING, OFF, STARTING, ERROR, INTERRUPTED`
  - `@dataclass(frozen=True) Workload(kind: str, namespace: str, name: str, replicas: int | None, suspend: bool | None, annotations: dict[str, str], ready: int = 0)` (`replicas` for Deployment/StatefulSet, `suspend` for CronJob)
  - `@dataclass App(cluster: str, name: str, namespace: str, kind: AppKind, state: AppState, reason: str, workloads: list[Workload], by: str = "", at: str = "", error: str = "", category: str = "", ingress_url: str = "", pending_commits: int = 0)`
  - `annotations.py`: constants `STATE = "power.arcanexus.com/state"`, `BY`, `AT`, `ERROR`, `REPLICAS = "power.arcanexus.com/replicas"`, `SUSPEND = "power.arcanexus.com/suspend"`; `state_of(app_annotations: dict) -> AppState` (absent → ON)
  - `classify(name: str, resources: list[dict], settings: Settings) -> tuple[AppKind, str]`: protected list → PROTECTED; any `DaemonSet` or `HorizontalPodAutoscaler` in `status.resources` → UNSTOPPABLE with reason `"DaemonSet"`/`"HPA"`; in `settings.operators` → OPERATOR; else SIMPLE.
  - `@dataclass(frozen=True) Step(action: Literal["pause_argo", "resume_argo", "scale", "suspend", "wait_gone", "wait_healthy", "annotate_app", "clear_app"], target: Workload | None = None, value: int | bool | None = None)`
  - `stop_plan(app: App, recipe: OperatorRecipe | None) -> list[Step]`; `start_plan(app: App, recipe: OperatorRecipe | None) -> list[Step]`; `blockers(app: App, pods: list[dict], recipe: OperatorRecipe | None) -> list[str]`

- [ ] **Step 1: Failing tests:**
  - `test_protected_wins` (`argocd` with a DaemonSet → PROTECTED).
  - `test_daemonset_unstoppable`, `test_hpa_unstoppable` (reason text `"DaemonSet"` / `"HPA"`).
  - `test_simple_stop_plan_order`: steps are `annotate_app(stopping)`, `pause_argo`, then one `scale` to 0 per Deployment/StatefulSet and one `suspend` True per CronJob, then `wait_gone`.
  - `test_operator_stop_plan_order`: operator Deployment scaled first, then `wait_gone` on its pods, then every Deployment/StatefulSet of the recipe namespaces.
  - `test_operator_start_plan_order`: StatefulSets first, then Deployments, then the operator, then `resume_argo`, then `wait_healthy`.
  - `test_start_restores_annotated_values`: Deployment annotated `replicas=3` → `scale` value 3; annotated `0` → value 0; CronJob annotated `suspend=true` → `suspend` True (Review Focus 1, 2).
  - `test_blocked_by_job_pods`: a pod labelled `ansible-awx-job-id` in ns `ascender` → `blockers == ["1 job en cours"]`; none → `[]`.
  - `test_state_of`: no annotation → ON; `"off"` → OFF; unknown value → ERROR.
- [ ] **Step 2:** Run → FAIL; implement; run → PASS. **Commit** `[ADD] App model and stop/start plans`.

### Task 5: Kubernetes operations and the executor

**Files:**
- Create: `src/kube_power/kubeops.py`, `src/kube_power/power.py`, `tests/conftest.py`, `tests/test_power.py`

**Interfaces:**
- Consumes: `Step`, `App`, `Workload`, `stop_plan`, `start_plan` (Task 4).
- Produces:
  - `class KubeOps(Protocol)`: `get_application(name) -> dict`, `patch_application(name, patch: dict) -> None`, `get_workload(kind, ns, name) -> dict`, `patch_workload(kind, ns, name, patch: dict) -> None` (Deployment/StatefulSet via `/scale` for replicas plus metadata patch for annotations), `list_pods(ns, selector: str = "") -> list[dict]`, `create_event(involved: dict, reason: str, message: str) -> None`.
  - `KubernetesOps(app_api: ApiClient, app_namespace: str, target_api: ApiClient)` (Applications on the Argo CD cluster, workloads on the target cluster).
  - `FakeOps` in `tests/conftest.py`: in-memory dicts, records every call in `calls: list[tuple]`.
  - `class PowerExecutor(ops: KubeOps, clock: Callable[[], float] = time.monotonic, sleep: Callable = asyncio.sleep)`; `async run(app: App, steps: list[Step], user: str, timeout: int) -> AppState`.
  - Patches: `pause_argo` = `{"spec": {"syncPolicy": {"automated": {"enabled": False}}}}`; `resume_argo` = `enabled: True`; save on first touch only: before scaling a workload, write `REPLICAS` (or `SUSPEND`) **only if not already present** (idempotent retries); restoring removes the annotation (`null`).

- [ ] **Step 1: Failing tests:**
  - `test_stop_then_start_round_trip`: Deployment replicas 2 + StatefulSet 1 + CronJob not suspended → after stop: replicas 0/0, suspend True, annotations saved, Application `enabled False`, app annotation `state=off`, `by=alex`; after start: 2/1/False, no `power.*` annotations left, `enabled True`.
  - `test_chart_without_replicas_restored` (Review Focus 1): live `replicas` 3 with no replicas in the Argo desired manifest → start sets 3.
  - `test_already_zero_stays_zero` (Review Focus 2).
  - `test_retry_does_not_overwrite_saved_replicas`: run stop, simulate crash after the first `scale`, run stop again → `REPLICAS` annotation still holds the original value.
  - `test_stop_timeout_sets_error`: pods never disappear, fake clock past 300 s → `AppState.ERROR`, app annotation `error` lists the remaining pods.
  - `test_start_timeout_keeps_autosync_enabled`.
  - `test_no_delete_calls`: across all tests, `FakeOps.calls` never contains a delete.
- [ ] **Step 2:** Run → FAIL; implement `KubeOps`, `FakeOps`, `PowerExecutor`; run → PASS.
- [ ] **Step 3:** `KubernetesOps`: thin mapping to `CustomObjectsApi` (argoproj.io/v1alpha1 applications), `AppsV1Api.patch_namespaced_*_scale`, `BatchV1Api.patch_namespaced_cron_job`, `CoreV1Api.list_namespaced_pod`, `EventsV1Api`. Unit-test one call per method with `unittest.mock` on the API classes (`test_kubernetes_ops_paths`).
- [ ] **Step 4: Commit** `[ADD] Executor that stops and starts apps without deleting anything`.

### Task 6: Inventory, state cache and real time

**Files:**
- Create: `src/kube_power/inventory.py`, `src/kube_power/state.py`, `tests/test_inventory.py`, `tests/test_state.py`

**Interfaces:**
- Consumes: `ClusterRegistry` (Task 3), `classify`, `state_of` (Task 4), `KubeOps` (Task 5).
- Produces:
  - `build_app(cluster: str, application: dict, workloads: list[Workload], settings: Settings) -> App` (category from label `power.arcanexus.com/category`, ingress URL from the first Ingress in `status.resources` with a host, `pending_commits` = 1 when `status.sync.revision != status.operationState.syncResult.revision` while OFF, else 0).
  - `class EventHub`: `subscribe(visible: Callable[[str], bool]) -> asyncio.Queue`, `unsubscribe(q)`, `publish(event: dict) -> None`; event shape `{"type": "state", "cluster", "app", "state", "by", "at", "error"}`.
  - `class StateCache(registry, settings, hub)`: `apps(clusters: Iterable[str] | None) -> list[App]`, `get(cluster, name) -> App`, `async run() -> None` (one watch loop per cluster on Applications, Deployments, StatefulSets, CronJobs; refresh counts every 30 s; on startup, any app in STOPPING/STARTING whose action is not running in this process becomes INTERRUPTED).
  - Watch loops restart with backoff (1 s → 30 s) and mark the cluster `reachable=False` with the error while down.

- [ ] **Step 1: Failing tests:** `test_build_app_from_application` (fixture Application JSON in `tests/data/`), `test_pending_commits_when_off`, `test_interrupted_on_startup` (Review Focus 3: annotation `stopping`, no running task → INTERRUPTED; a later `run` of the stop plan completes to OFF), `test_hub_filters_by_visibility` (subscriber with `visible = lambda c: c == "lab"` never receives a `k3s` event), `test_state_event_published_on_change` (Application annotation change → one event; pod count change only → no SSE event).
- [ ] **Step 2:** Run → FAIL; implement; run → PASS. **Commit** `[ADD] Live state of apps across clusters`.

### Task 7: Resources: requests/limits, metrics-server, Prometheus

**Files:**
- Create: `src/kube_power/resources.py`, `tests/test_resources.py`

**Interfaces:**
- Produces:
  - `@dataclass Resources(cpu_request: float, cpu_limit: float, mem_request: int, mem_limit: int, cpu_used: float | None, mem_used: int | None, cpu_peak_7d: float | None, mem_peak_7d: int | None, pods_ready: int, pods_expected: int, pods_failed: int, jobs_running: int, cronjobs_active: int, cronjobs_suspended: int)` (CPU in cores, memory in bytes)
  - `sum_requests(pods: list[dict]) -> tuple[float, float, int, int]` (parses `100m`, `1.5`, `256Mi`, `1G`)
  - `async metrics_usage(api: ApiClient, namespaces: list[str]) -> dict[str, tuple[float, int]]` keyed by pod name (metrics.k8s.io v1beta1)
  - `class PrometheusClient(url: str, auth: httpx.Auth | None)`: `async peaks(namespaces: list[str], pods: list[str]) -> tuple[float, int]` using `max_over_time(sum(rate(container_cpu_usage_seconds_total{namespace=~"...",pod=~"...",container!=""}[5m]))[7d:5m])` and the same with `container_memory_working_set_bytes`; returns `(None, None)` on any error (logged once per cluster).
  - `node_usage(nodes: list[dict], pods: list[dict]) -> list[NodeUsage]` with `NodeUsage(name, cpu_alloc, mem_alloc, cpu_req, mem_req, blocks: list[tuple[str, int]])` (app name, memory request on that node) for the Nodes view.
  - An OFF app keeps the requests saved at stop (annotation `power.arcanexus.com/requests` on the Application, JSON `{"cpu":..,"mem":..}`) — add the constant to `annotations.py` and the write to the stop plan (`annotate_app` step value).

- [ ] **Step 1: Failing tests:** `test_quantity_parsing` (`"100m"` → 0.1, `"256Mi"` → 268435456, `"1G"` → 10**9), `test_sum_requests_ignores_completed_pods`, `test_prometheus_error_gives_none` (httpx MockTransport 500), `test_prometheus_query_text` (asserts the exact query strings above), `test_node_usage_blocks`, `test_off_app_shows_saved_requests`.
- [ ] **Step 2:** Run → FAIL; implement; run → PASS. **Commit** `[ADD] Requests, live usage and 7-day peaks`.

### Task 8: History and audit

**Files:**
- Create: `src/kube_power/history.py`, `tests/test_history.py`

**Interfaces:**
- Produces: `@dataclass Entry(at: str, cluster: str, app: str, action: Literal["stop", "start"], user: str, result: str, duration_s: float)`; `class History(core: CoreV1Api, namespace: str, size: int)`: `add(entry) -> None` (ConfigMap `kube-power-history`, key `history.json`, newest first, trimmed to `size`, conflict on update → re-read and retry 3 times), `list(cluster=None, app=None, user=None) -> list[Entry]`. `PowerExecutor.run` calls `history.add` and `ops.create_event` and logs one JSON line `{"event": "power", ...}`.
- [ ] **Step 1: Failing tests:** `test_ring_buffer_trims_to_size` (101 adds, size 100 → 100 entries, oldest dropped), `test_conflict_retry`, `test_filters`.
- [ ] **Step 2:** Run → FAIL; implement; run → PASS. **Commit** `[ADD] History of actions`.

### Task 9: Authentication and roles (ported)

**Files:**
- Create: `src/kube_power/auth.py`, `src/kube_power/oidc.py`, `src/kube_power/web/login.py`, `src/kube_power/web/csrf.py`, `src/kube_power/web/dex.py`, `tests/test_auth.py`, `tests/test_login.py`, `tests/test_csrf.py`

**Interfaces:**
- Consumes: kube-tower `auth.py` (`User`, `ensure_secret`, `Authenticator`), `oidc.py` (`OidcClient`), `web/login.py` (`add_login`, `current_user`, `can`, `visible_clusters`), `web/csrf.py` (`add_csrf_protection`), `web/dex.py`.
- Produces: same names; `required_permissions(method, path, query)` maps `POST /api/clusters/{c}/apps/{a}/stop|start` → `("power",)`; `User.sees(cluster: str) -> bool` (fnmatch on `clusters` patterns, None = all). Secret name `kube-power-auth`, session cookie `kube_power_session`. Sessions: kube-tower's signed-cookie mechanism without Redis (one replica).
- [ ] **Step 1:** Port kube-tower's `test_auth.py`, `test_login.py`, `test_csrf.py`, `test_dex.py` with names changed; add `test_power_permission_required` (readonly → 403 on stop) and `test_user_sees_patterns`.
- [ ] **Step 2:** Run → FAIL; port; run → PASS. **Commit** `[ADD] Login, OIDC, Dex, API keys and roles like kube-tower`.

### Task 10: JSON API and SSE

**Files:**
- Create: `src/kube_power/web/app.py`, `src/kube_power/web/api.py`, `tests/test_api.py`

**Interfaces:**
- Consumes: `StateCache`, `EventHub` (Task 6), `Resources` (Task 7), `History` (Task 8), `PowerExecutor` (Task 5), login helpers (Task 9).
- Produces (all under auth; every handler filters by `current_user().sees(cluster)`):
  - `GET /api/apps?cluster=` → `[{cluster, name, namespace, kind, state, reason, by, at, error, category, argocdUrl, ingressUrl, pendingCommits, resources: {...Resources}}]`
  - `GET /api/clusters` → `[{name, reachable, error, cpuAlloc, memAlloc, cpuReq, memReq, freedCpu, freedMem}]`
  - `GET /api/clusters/{cluster}/nodes` → `NodeUsage` list
  - `GET /api/clusters/{cluster}/apps/{name}/plan` → `{steps: [...], freedCpu, freedMem, blockers: [...]}`
  - `POST /api/clusters/{cluster}/apps/{name}/stop` and `/start` → 202 `{state}`; 409 `{"error": ...}` when PROTECTED, UNSTOPPABLE, blocked, or an action already runs for that app; 403 without `power` or cluster not visible; 404 unknown app.
  - `GET /api/events` → `text/event-stream`, `event: state` lines, `: ping` every 15 s.
  - `GET /api/history?cluster=&app=&user=`, `GET /healthz`, `GET /readyz` (ready once every cluster had one successful list).
  - `argocdUrl` = `f"{cluster.argocd.url.rstrip('/')}/applications/{cluster.argocd.namespace}/{name}"` or `""`.
- [ ] **Step 1: Failing tests** (FastAPI TestClient, FakeOps, two clusters `k3s` and `lab`): `test_list_apps_filtered_by_role` and `test_stop_forbidden_on_invisible_cluster` (Review Focus 4: role `clusters: ["lab"]` → `k3s` absent from list, 403 on stop), `test_stop_protected_409`, `test_stop_blocked_409` (job pod), `test_double_stop_409`, `test_argocd_url`, `test_sse_stream_sends_state_event`, `test_csrf_required_on_post`.
- [ ] **Step 2:** Run → FAIL; implement; run → PASS. **Commit** `[ADD] API and live events`.

### Task 11: User interface (three views)

**Files:**
- Create: `src/kube_power/web/ui.py`, `src/kube_power/web/templates/{base,cards,table,nodes,_app_card,_app_row,_app_detail,_confirm,history,login}.html`, `src/kube_power/web/static/{kube-power.css,kube-power.js,icons.svg,logo.svg,favicon.svg}`, `tests/test_ui.py`

**Interfaces:**
- Consumes: API of Task 10 (the pages render server-side from `StateCache` for the first paint, then `kube-power.js` subscribes to `/api/events` and refetches `/api/apps` on state events and every 30 s).
- Produces: routes `GET /` (redirects to the remembered view, default `cards`), `GET /cards`, `GET /table`, `GET /nodes`, `GET /history`, `GET /login`; header shared in `base.html` (cluster select, view switch with grid/list/bars icons in the order Cards, Table, Nodes, live dot with text "en direct"/"reconnexion…", history icon, user menu with theme toggle and logout).
- UI rules (from the UX/UI doc): state = icon + word; locked icon instead of a switch for PROTECTED, banned icon for UNSTOPPABLE; chips with icons for RAM, CPU, pods, jobs; Argo CD and app links as icon links with `aria-label`; card/row updated in place without re-sorting while visible; `aria-live="polite"` region announcing state changes; confirmation dialog `<dialog>` with sentence and button "Éteindre <app>"; blocked button disabled with its reason; readonly users see disabled controls labelled "lecture seule"; dark and light themes like kube-tower; bottom tab bar under 640 px.
- [ ] **Step 1: Failing tests:** `test_default_view_is_cards`, `test_view_switch_links`, `test_protected_card_has_no_switch`, `test_icons_have_labels` (every `<svg>` inside a button or link has an `aria-label` on that element), `test_confirm_button_names_app`, `test_readonly_controls_disabled`.
- [ ] **Step 2:** Run → FAIL; implement templates, CSS (port kube-tower's tokens and themes), JS (SSE with reconnect, refetch, in-place update, localStorage view); run → PASS.
- [ ] **Step 3:** Manual check with `uvicorn kube_power.web.app:dev_app` against a kind cluster (Task 13's script), at 390 px and 1280 px, keyboard only. Take screenshots into `docs/images/` (cards, table, nodes, detail, confirm, login, dark). **Commit** `[ADD] Cards, table and nodes views`.

### Task 12: Metrics, entrypoint, Dockerfile and Helm chart

**Files:**
- Create: `src/kube_power/metrics.py`, `src/kube_power/main.py`, `Dockerfile`, `charts/kube-power/**`, `docs/chart-values.md`, `tests/test_metrics.py`, `tests/test_chart.py`
- Modify: `.github/workflows/tests.yml` (helm job: `helm lint charts/kube-power`, `helm template` with ingress, serviceMonitor, dex, networkPolicy on, and `test_chart.py` rendering checks)

**Interfaces:**
- Produces metrics: `kube_power_app_state{cluster,app}` (0 off, 1 on, 2 in progress, 3 error), `kube_power_actions_total{cluster,app,action,result}`, `kube_power_freed_memory_bytes{cluster}`, `kube_power_freed_cpu_cores{cluster}`, `kube_power_cluster_reachable{cluster}`.
- Chart: values from the design doc (`image`, `ingress.host`, `auth.*` like kube-tower, `clusters[]` like kube-tower plus `argocd.url`, `argocd.namespace`, `argocd.cluster`, `prometheus.url`, `prometheus.existingSecret`), `networkPolicy` (web port only from `kube-system`, metrics port only from the Prometheus namespace value), `metrics.serviceMonitor`, `resources` requests 50m/96Mi limit 256Mi, `config` rendered to ConfigMap. ClusterRole verbs exactly: applications.argoproj.io get/list/watch/patch; deployments, statefulsets and `/scale` get/list/watch/patch; cronjobs get/list/watch/patch; daemonsets, horizontalpodautoscalers, pods, nodes, ingresses get/list/watch; metrics.k8s.io pods, nodes get/list; events create; Role in its own namespace: configmaps get/update/create (history only, `resourceNames` for get/update), secrets get on the auth and cluster Secrets by name.
- Dockerfile: port kube-tower's (two stages, `--platform=$BUILDPLATFORM`, musllinux wheels per arch, non-root user 65532, read-only root filesystem compatible).
- [ ] **Step 1: Failing tests:** `test_no_kube_tower_reference` (no file under `src/`, `charts/` or `Dockerfile` contains `kube_tower`, `kube-tower` or `ghcr.io/arcanexus/kube-tower`, apart from attribution comments starting `# Adapted from kube-tower`), `test_chart_has_no_volume_but_tmp` (the Deployment mounts only an `emptyDir` on `/tmp` and the config ConfigMap), `test_state_gauge_values`, `test_chart_has_no_delete_verb` (renders the chart, asserts no `delete`/`create` verb on apps/batch resources), `test_chart_networkpolicy_ports`, `test_chart_config_roundtrip` (rendered ConfigMap loads with `load_settings`).
- [ ] **Step 2:** Run → FAIL; implement; run → PASS; `docker buildx build --platform linux/amd64,linux/arm64,linux/arm/v7 .` succeeds locally or in CI. **Commit** `[ADD] Entrypoint, metrics, image and Helm chart`.

### Task 13: Release pipelines and e2e

**Files:**
- Create: `.github/workflows/docker-publish.yml`, `.github/workflows/helm-publish.yml`, `.github/workflows/release.yml`, `.github/scripts/release.py`, `tests/test_release.py`, `.github/workflows/e2e.yml`, `tests/e2e/` (kind config, Argo CD install, demo apps, `run.sh`)

**Interfaces:**
- Consumes: Dockerfile and chart (Task 12).
- Produces: ported workflows with `kube-tower` → `kube-power`: docker on tag `v*.*.*` and PR (build only), platforms `linux/amd64,linux/arm/v7,linux/arm64`, tags from `docker/metadata-action` (`X.Y.Z`, `X.Y`, `X`, `latest` except rc); helm publish `oci://ghcr.io/${OWNER,,}/charts`; release creates the GitHub Release from `release.py` notes; `release.py` with `REPO = "Arcanexus/kube-power"`, chart path `charts/kube-power/Chart.yaml`.
- e2e: kind cluster, Argo CD chart, a parent Application that manages two child Applications (root-like, `selfHeal: true`, `ignoreDifferences` on `.spec.syncPolicy.automated.enabled` with `RespectIgnoreDifferences=true`), child `demo` (Deployment without `replicas` in its manifest, CronJob) and child `fake-operator` (operator Deployment that recreates a worker Deployment); kube-power installed from the PR's chart and image. Script: stop `demo` → 0 pods, child `enabled false`, still paused after 120 s; start → Synced/Healthy with original replicas; same for `fake-operator` with the operator recipe.
- [ ] **Step 1: Failing tests:** port kube-tower's `test_release.py` (tag matches pyproject and Chart, CHANGELOG section required for final tags, rc notes from `[Unreleased]`).
- [ ] **Step 2:** Run → FAIL; port `release.py`; run → PASS.
- [ ] **Step 3:** Push the branch; `e2e.yml` and `docker-publish.yml` (build only) pass on the PR. **Commit** `[ADD] Release pipelines and end-to-end test`.

### Task 14: Documentation, wiki and website

**Files:**
- Create: `docs/{README,quick-start,installation,configuration,clusters,authentication,rbac,recipes,ui-cards,ui-table,ui-nodes,api,metrics,permissions,security,troubleshooting,upgrading,development,chart-values}.md`, `.github/scripts/docs_to_wiki.py`, `tests/test_docs_to_wiki.py`, `.github/workflows/wiki.yml`, `.github/workflows/pages.yml`, `site/{index.html,style.css,site.js}`
- Modify: `README.md` (features table with icons, screenshots, quick start, links to site and wiki, badges)

**Interfaces:**
- Consumes: screenshots from Task 11, chart values from Task 12.
- Produces: `docs_to_wiki.py` ported with its `PAGES` list naming every page above; `wiki.yml` on push to main touching `docs/**`; `pages.yml` on `site/**` or `docs/images/**`; `docs/recipes.md` explains simple/operator/protected/unstoppable and the root `ignoreDifferences` snippet (Review Focus 5).
- [ ] **Step 1: Failing test:** ported `test_docs_to_wiki.py` plus `test_every_doc_is_in_pages` (each `docs/*.md` appears in `PAGES`).
- [ ] **Step 2:** Run → FAIL; port; write docs and site; run → PASS. **Commit** `[ADD] Documentation, wiki and website`.

### Task 15: First release and deployment on the k3s cluster (gitops-argocd)

**Files (repo `Arcanexus/gitops-argocd`):**
- Create: `apps/kube-power/application.yaml` (Application from `oci://ghcr.io/arcanexus/charts`, chart `kube-power`, `targetRevision` = released version, values: host `power.arcanexus.com`, OIDC issuer `https://authentik.arcanexus.com/application/o/kube-power/`, `auth.groups: {kube-power-admins: admin}`, `argocd.url` = the Argo CD URL, Prometheus `http://kube-prometheus-stack-prometheus.kube-prometheus-stack.svc:9090`, Ascender operator recipe) plus an ExternalSecret `kube-power-oidc` from SSM `/authentik/kube-power` (clientId and clientSecret in one parameter).
- Modify: `bootstrap/root.yaml` (`ignoreDifferences` for `argoproj.io/Application` on `jqPathExpressions: [".spec.syncPolicy.automated.enabled", ".metadata.annotations[\"power.arcanexus.com/*\"]"]` written as explicit keys, `syncOptions: RespectIgnoreDifferences=true`); authentik blueprint for provider/application `kube-power` and group `kube-power-admins` where the other apps' blueprints live; `scripts/ssm-kube-power.sh` and `.ps1` in project files.
- [ ] **Step 1:** After Alex tags `v0.1.0` and the image and chart exist on ghcr, open the gitops PR; `helm template` the Application values locally; note that `root.yaml` must be re-applied by hand (`kubectl apply -f bootstrap/root.yaml`, zsh and PowerShell).
- [ ] **Step 2:** With Alex: log in, stop and start one small app (stash), then Ascender with no job running; check the acceptance list of the design doc.

---

## Execution order and PRs

| PR | Tasks | Repo |
| --- | --- | --- |
| 1 | 1, 2, 3 | kube-power |
| 2 | 4, 5 | kube-power |
| 3 | 6, 7, 8 | kube-power |
| 4 | 9, 10 | kube-power |
| 5 | 11 | kube-power |
| 6 | 12, 13 | kube-power |
| 7 | 14 | kube-power |
| 8 | 15 | gitops-argocd (after Alex's tag `v0.1.0`) |
