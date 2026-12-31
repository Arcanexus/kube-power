"""Screenshots of the UI for docs/images/, from a demo app fed with sample clusters (no cluster needed).

    python .github/scripts/screenshots.py            # every screenshot
    python .github/scripts/screenshots.py cards nodes  # only these (take again only what changed)
    python .github/scripts/screenshots.py --serve      # the demo app on http://127.0.0.1:8765 to try it by hand

Needs Playwright with Chromium (pip install playwright && playwright install chromium) besides the test requirements.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import logging
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from kube_power import annotations as ann  # noqa: E402
from kube_power.clusters import Cluster, ClusterStatus  # noqa: E402
from kube_power.config import (  # noqa: E402
    ApiKey,
    ArgocdSettings,
    AuthSettings,
    McpOauthSettings,
    McpSettings,
    NotificationTarget,
    OidcSettings,
    OperatorRecipe,
    ScheduleRule,
    SchedulesSettings,
    Settings,
)
from kube_power.history import Entry  # noqa: E402
from kube_power.logger import LogBuffer  # noqa: E402
from kube_power.model import AppState  # noqa: E402
from kube_power.resources import requests_annotation  # noqa: E402
from kube_power.state import EventHub, StateCache  # noqa: E402
from kube_power.web.app import create_app  # noqa: E402

IMAGES = ROOT / "docs" / "images"
PORT = 8765
GI = 1024**3


def application(name, ns, kinds, category="", state="", by="", url="", at="2026-12-21T09:12:00Z", error=""):
    annotations = {}
    if state:
        annotations.update({ann.STATE: state, ann.BY: by, ann.AT: at})
    if error:
        annotations[ann.ERROR] = error
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {
            "name": name,
            "namespace": "argocd",
            "labels": {ann.CATEGORY: category} if category else {},
            "annotations": annotations,
        },
        "spec": {
            "destination": {"server": "https://kubernetes.default.svc", "namespace": ns},
            "syncPolicy": {"automated": {"selfHeal": True}},
        },
        "status": {
            "resources": [{"group": "apps", "kind": k, "namespace": ns, "name": n} for k, n in kinds],
            "sync": {"status": "Synced"},
            "health": {"status": "Healthy"},
            "summary": {"externalURLs": [url]} if url else {},
        },
    }


def workload(kind, ns, name, replicas=1, annotations=None, spec=None):
    obj = {"kind": kind, "metadata": {"name": name, "namespace": ns, "annotations": dict(annotations or {}), "labels": {}}}
    if kind == "CronJob":
        obj["spec"] = {"suspend": bool(annotations)}
    else:
        obj["spec"] = {"replicas": replicas, "selector": {"matchLabels": {"app": name}}}
        obj["spec"]["template"] = {"metadata": {"labels": {"app": name}}, "spec": spec or {}}
        obj["status"] = {"readyReplicas": replicas}
    return obj


def template(cpu, memory, limit, **rules):
    """The pod template of an app that is off: its requests, its memory limit and its placement rules."""
    resources = {"requests": {"cpu": cpu, "memory": memory}, "limits": {"memory": limit}}
    return {"containers": [{"name": "main", "resources": resources}], **rules}


def pod(name, ns, app, node, cpu="250m", memory="512Mi", job=False, phase="Running"):
    meta = {"name": name, "namespace": ns, "labels": {"app": app}}
    if job:
        meta["ownerReferences"] = [{"kind": "Job", "name": name}]
    return {
        "metadata": meta,
        "spec": {
            "nodeName": node,
            "containers": [
                {"name": "main", "resources": {"requests": {"cpu": cpu, "memory": memory}, "limits": {"memory": memory}}}
            ],
        },
        "status": {"phase": phase, "containerStatuses": [{"ready": True}]},
    }


def node(name, cpu="8", memory="16Gi", **labels):
    return {
        "metadata": {"name": name, "labels": {"kubernetes.io/hostname": name, **labels}},
        "status": {"allocatable": {"cpu": cpu, "memory": memory}},
    }


class Source:
    def __init__(self, applications, workloads, pods, nodes):
        self.objects = {"Application": applications, "Deployment": [], "StatefulSet": [], "CronJob": []}
        for w in workloads:
            self.objects[w["kind"]].append(w)
        self.pods_list, self.nodes_list = pods, nodes

    def list(self, kind):
        return copy.deepcopy(self.objects.get(kind, [])), "1"

    def watch(self, kind, resource_version):
        yield from ()

    def pods(self):
        return copy.deepcopy(self.pods_list)

    def nodes(self):
        return self.nodes_list

    def metrics(self, namespaces):
        return {}

    def node_metrics(self):
        return {}

    def prometheus(self):
        return None

    def ops(self):
        return None


CACHE = {
    "volumes": [{"name": "transcoding", "emptyDir": {}}],
    "containers": [{"name": "main", "volumeMounts": [{"name": "transcoding", "mountPath": "/tmp/transcoding"}]}],
}


def sources() -> dict[str, Source]:
    off = {ann.REPLICAS: "1"}
    k3s = Source(
        [
            application(
                "immich",
                "immich",
                [("Deployment", "immich-server"), ("StatefulSet", "immich-postgres")],
                "photos",
                url="https://photos.example.com/",
            ),
            application(
                "jellyfin", "jellyfin", [("Deployment", "jellyfin")], "media", "off", "alex", "https://media.example.com/"
            ),
            application(
                "paperless",
                "paperless",
                [("Deployment", "paperless"), ("StatefulSet", "paperless-db")],
                "documents",
                "off",
                "alex",
            ),
            application(
                "nextcloud",
                "nextcloud",
                [("Deployment", "nextcloud"), ("StatefulSet", "nextcloud-db")],
                "documents",
                url="https://cloud.example.com/",
            ),
            application("awx", "awx", [("Deployment", "awx-operator"), ("StatefulSet", "awx-postgres")], "automation"),
            application("n8n", "n8n", [("Deployment", "n8n")], "automation", "stopping", "alex"),
            application("argocd", "argocd", [("Deployment", "argocd-server")], "platform"),
            application("ingress-nginx", "ingress-nginx", [("Deployment", "ingress-nginx-controller")], "platform"),
            application(
                "grafana",
                "grafana",
                [("Deployment", "grafana")],
                "platform",
                "error",
                "alex",
                "https://grafana.example.com/",
                error="Deployment grafana/grafana: 0/1 pods ready after 10 min",
            ),
            application("node-exporter", "monitoring", [("DaemonSet", "node-exporter")], "platform"),
        ],
        [
            workload("Deployment", "immich", "immich-server", 2, spec=CACHE),
            workload("StatefulSet", "immich", "immich-postgres"),
            workload("Deployment", "jellyfin", "jellyfin", 0, off, template("1", "4Gi", "4Gi", nodeSelector={"gpu": "intel"})),
            workload("Deployment", "paperless", "paperless", 0, off, template("500m", "1536Mi", "2Gi")),
            workload("StatefulSet", "paperless", "paperless-db", 0, off, template("250m", "512Mi", "1Gi")),
            workload("Deployment", "nextcloud", "nextcloud"),
            workload("StatefulSet", "nextcloud", "nextcloud-db"),
            workload("Deployment", "awx", "awx-operator"),
            workload("StatefulSet", "awx", "awx-postgres"),
            workload("Deployment", "n8n", "n8n"),
            workload("Deployment", "grafana", "grafana"),
            workload("Deployment", "argocd", "argocd-server"),
            workload("Deployment", "ingress-nginx", "ingress-nginx-controller"),
        ],
        [
            pod("immich-server-1", "immich", "immich-server", "k3s-1", "500m", "2Gi"),
            pod("immich-server-2", "immich", "immich-server", "k3s-2", "500m", "2Gi"),
            pod("immich-postgres-0", "immich", "immich-postgres", "k3s-1", "250m", "1Gi"),
            pod("nextcloud-1", "nextcloud", "nextcloud", "k3s-2", "500m", "1536Mi"),
            pod("nextcloud-db-0", "nextcloud", "nextcloud-db", "k3s-2", "250m", "1Gi"),
            pod("awx-operator-1", "awx", "awx-operator", "k3s-1", "100m", "256Mi"),
            pod("awx-postgres-0", "awx", "awx-postgres", "k3s-1", "250m", "1Gi"),
            pod("awx-job-42", "awx", "awx-job", "k3s-2", "1", "2Gi", job=True),
            pod("n8n-1", "n8n", "n8n", "k3s-1", "200m", "768Mi"),
            pod("argocd-server-1", "argocd", "argocd-server", "k3s-1", "250m", "512Mi"),
            pod("grafana-1", "grafana", "grafana", "k3s-2", "100m", "512Mi", phase="Pending"),
            pod("ingress-1", "ingress-nginx", "ingress-nginx-controller", "k3s-2", "100m", "256Mi"),
        ],
        [node("k3s-1", "4", "8Gi"), node("k3s-2", "4", "8Gi", gpu="intel")],
    )
    for a in k3s.objects["Application"]:
        if a["metadata"]["name"] == "jellyfin":
            a["metadata"]["annotations"][ann.REQUESTS] = requests_annotation(1.0, 4 * GI, 1430 * 2**20)
        if a["metadata"]["name"] == "paperless":
            a["metadata"]["annotations"][ann.REQUESTS] = requests_annotation(0.75, 2 * GI)
    lab = Source(
        [
            application("gitea", "gitea", [("Deployment", "gitea")], "dev", url="https://git.example.com/"),
            application("harbor", "harbor", [("Deployment", "harbor")], "dev", "off", "camille", "https://hub.example.com/"),
            application("renovate", "renovate", [("Deployment", "renovate")], "dev", "starting", "camille"),
        ],
        [
            workload("Deployment", "gitea", "gitea"),
            workload("Deployment", "harbor", "harbor", 0, off, template("500m", "1536Mi", "2Gi")),
            workload("Deployment", "renovate", "renovate"),
        ],
        [
            pod("gitea-1", "gitea", "gitea", "lab-1", "250m", "512Mi"),
            pod("renovate-1", "renovate", "renovate", "lab-1", "250m", "768Mi"),
        ],
        [node("lab-1", "2", "4Gi")],
    )
    lab.objects["Application"][1]["metadata"]["annotations"][ann.REQUESTS] = requests_annotation(0.5, 1536 * 2**20, 1100 * 2**20)
    return {"k3s": k3s, "lab": lab}


class History:
    def list(self, cluster=None, app=None, user=None):
        entries = [
            Entry("2026-12-21T09:12:00Z", "k3s", "jellyfin", "stop", "alex", "off", 34.0),
            Entry("2026-12-21T09:13:00Z", "k3s", "paperless", "stop", "alex", "off", 51.0),
            Entry("2026-12-20T18:40:00Z", "k3s", "immich", "start", "alex", "on", 96.0),
            Entry("2026-12-20T08:05:00Z", "k3s", "immich", "stop", "camille", "off", 41.0),
        ]
        return [e for e in entries if (cluster in (None, e.cluster)) and (app in (None, e.app)) and (user in (None, e.user))]


class Registry:
    def __init__(self):
        argocd = ArgocdSettings(url="https://argocd.example.com/")
        self.by_name = {
            "k3s": Cluster("k3s", "https://k3s", "secret", None, argocd=argocd),
            "lab": Cluster("lab", "https://lab", "secret", None),
        }

    def clusters(self):
        return list(self.by_name.values())

    def statuses(self):
        return [ClusterStatus(c.name, c.server, c.source, True, "v1.35.2+k3s1") for c in self.by_name.values()]

    def get(self, name):
        return self.by_name.get(name)


def day(days, hour):
    return (datetime.now() + timedelta(days=days)).strftime(f"%Y-%m-%d {hour:02}:00")


def demo_logs() -> LogBuffer:
    """A morning of kube-power, as it writes it."""
    buffer, start = LogBuffer(), datetime.now().replace(hour=7, minute=0, second=0).timestamp()
    immich, jellyfin, grafana = ({"cluster": "k3s", "app": a} for a in ("immich", "jellyfin", "grafana"))
    lines = [
        (0, "INFO", "main", "kube-power 1.2.0 started: 2 cluster(s), UI on 8080, metrics on 9090", {}),
        (0, "INFO", "main", "protected apps: argocd, kube-power, ingress-nginx; 7 schedule rule(s), "
         "2 notification target(s), login on", {}),
        (1, "INFO", "state", "cluster k3s read: 10 application(s), 2 off, 3 without a switch", {"cluster": "k3s"}),
        (1, "INFO", "state", "cluster lab read: 3 application(s), 1 off, 0 without a switch", {"cluster": "lab"}),
        (2, "INFO", "schedule", "schedule media-night: end, due at 2026-12-24T06:00:00Z", {}),
        (2, "INFO", "actions", "start k3s/immich asked by schedule:media-night", {**immich, "user": "schedule:media-night"}),
        (98, "INFO", "power", "start k3s/immich by schedule:media-night: on after 96 s",
         {**immich, "user": "schedule:media-night", "result": "on"}),
        (1520, "WARNING", "state", "cluster lab unreachable: connection refused", {"cluster": "lab"}),
        (1612, "INFO", "state", "cluster lab answers again", {"cluster": "lab"}),
        (4310, "INFO", "login", "alex (admin) logged in with SSO from 192.0.2.10", {"user": "alex"}),
        (4342, "INFO", "actions", "stop k3s/jellyfin asked by alex", {**jellyfin, "user": "alex"}),
        (4376, "INFO", "power", "stop k3s/jellyfin by alex: off after 34 s", {**jellyfin, "user": "alex", "result": "off"}),
        (4400, "INFO", "actions", "start k3s/grafana asked by alex", {**grafana, "user": "alex"}),
        (5000, "WARNING", "power", "start k3s/grafana by alex: error after 600 s: "
         "Deployment grafana/grafana: 0/1 pods ready after 10 min",
         {**grafana, "user": "alex", "result": "error"}),
        (5010, "INFO", "notify", "notification phone: sent", {}),
        (5010, "WARNING", "notify", "notification chat: not sent: the URL is missing or empty", {}),
    ]  # fmt: skip
    for seconds, level, name, message, fields in lines:
        record = logging.LogRecord(f"kube_power.{name}", getattr(logging, level), "", 0, message, None, None)
        record.created = start + seconds
        vars(record).update(fields)
        buffer.handle(record)
    return buffer


def demo_app(auth: bool = False, mcp: bool = False):
    settings = Settings()
    settings.protected = ["argocd", "kube-power", "ingress-nginx"]
    settings.operators = {"awx": OperatorRecipe(namespaces=["awx"], operator_selector="", block_if_pods="app=awx-job")}
    settings.loses_data = ["gitea"]
    settings.notifications.targets = [
        NotificationTarget("phone", "ntfy", url="https://ntfy.example.com", topic="kube-power"),
        NotificationTarget("chat", "discord", url_file="/nowhere"),
    ]
    settings.clusters.argocd.url = "https://argocd.example.com/"
    settings.clusters.prometheus.url = "http://prometheus.monitoring:9090"
    settings.schedules = SchedulesSettings(
        rules=[
            ScheduleRule("media-night", "stop", "0 23 * * MON-FRI", until="0 7 * * *", categories=["media", "photos"]),
            ScheduleRule("photos-late", "stop", "0 1 * * *", until="0 9 * * *", categories=["photos"]),
            ScheduleRule("lab-weekend", "stop", "0 20 * * FRI", until="0 8 * * MON", clusters=["lab"]),
            ScheduleRule("holidays", "stop", at=day(3, 18), until=day(10, 8), apps=["nextcloud"]),
            ScheduleRule("lab-demo", "start", at=day(-9, 9), until=day(-8, 18), clusters=["lab"]),
            ScheduleRule("documents-month-end", "start", "0 6 L * *", categories=["documents"], force=False),
            ScheduleRule("awx-first-friday", "stop", "0 20 * * FRI#1", timezone="UTC", apps=["awx"], paused=True),
        ]
    )
    if auth:
        secrets = Path(tempfile.mkdtemp())
        (secrets / "admin.password").write_text("demo")
        (secrets / "session.key").write_text("k" * 40)
        settings.auth = AuthSettings(enabled=True, secret_dir=str(secrets))
    if mcp:
        key = secrets / "api.key"
        key.write_text("kp_" + "a" * 40)
        settings.auth.url = "https://kube-power.example.com/"
        settings.auth.api_keys = [
            ApiKey(n, key_file=str(key), expires=e) for n, e in (("homepage", ""), ("claude", "2030-01-31"))
        ]
        issuer = "https://authentik.example.com/application/o/"
        settings.auth.oidc = OidcSettings(issuer=issuer + "kube-power/", client_id="kube-power")
        settings.mcp = McpSettings(enabled=True, oauth=McpOauthSettings(True, "kube-power-mcp", issuer + "kube-power-mcp/"))
    data = sources()
    cache = StateCache(Registry(), settings, EventHub(), source_factory=lambda cluster, registry: data[cluster.name])
    cache.attach()
    for name in data:
        cache.resync(name)
        cache.stores[name].nodes = data[name].nodes()  # read by the refresh loop in the real app
    # Read from metrics-server (CPU, nodes) and Prometheus (RSS memory, 7-day peaks) by the loops of the real app
    store = cache.stores["k3s"]
    store.usage = {("immich", "immich-server-1"): (0.18, 0), ("immich", "immich-postgres-0"): (0.04, 0)}
    store.rss = {
        ("immich", "immich-server-1"): 780 * 2**20,
        ("immich", "immich-server-2"): 1240 * 2**20,
        ("immich", "immich-postgres-0"): 410 * 2**20,
        ("nextcloud", "nextcloud-1"): 890 * 2**20,
        ("nextcloud", "nextcloud-db-0"): 320 * 2**20,
        ("awx", "awx-operator-1"): 180 * 2**20,
        ("awx", "awx-postgres-0"): 260 * 2**20,
        ("n8n", "n8n-1"): 540 * 2**20,
        ("argocd", "argocd-server-1"): 610 * 2**20,
        ("grafana", "grafana-1"): 210 * 2**20,
        ("ingress-nginx", "ingress-1"): 190 * 2**20,
    }
    store.node_metrics = {"k3s-1": (1.3, 4400 * 2**20), "k3s-2": (3.4, 6900 * 2**20)}
    lab = cache.stores["lab"]
    lab.usage = {("gitea", "gitea-1"): (0.05, 330 * 2**20), ("renovate", "renovate-1"): (0.3, 480 * 2**20)}
    lab.node_metrics = {"lab-1": (0.6, 1900 * 2**20)}
    store.peaks = {"immich": (2.4, 3 * GI), "paperless": (0.9, 1250 * 2**20)}
    cache.running[("k3s", "n8n")] = AppState.STOPPING  # an action that runs, not an interrupted one
    cache.rebuild("k3s")
    app = create_app(settings, cache, history=History(), background=False)
    app.state.logs = demo_logs()
    return app


def serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server


# name: (path, width, height, theme, action)
SHOTS = {
    "cards": ("cards", 1280, 900, "light", None),
    "table": ("table", 1280, 720, "light", None),
    "nodes": ("nodes", 1280, 640, "light", None),
    "nodes-hover": ("nodes", 1280, 640, "light", "hover"),
    "nodes-placement": ("nodes", 1280, 640, "light", "placement"),
    "detail": ("cards", 1280, 900, "light", "detail"),
    "confirm": ("cards", 1280, 900, "light", "confirm"),
    "confirm-data": ("cards", 1280, 900, "light", "confirm-data"),
    "dark": ("cards", 1280, 900, "dark", None),
    "phone": ("cards", 390, 844, "light", None),
    "schedules": ("schedules", 1280, 1000, "light", None),
    "schedules-agenda": ("schedules", 1280, 900, "light", "agenda"),
    "schedules-table": ("schedules", 1280, 860, "light", "table"),
    "about": ("about", 1280, 900, "light", None),
    "administration": ("administration", 1280, 900, "light", None),
    "administration-clusters": ("administration?tab=clusters", 1280, 420, "light", None),
    "administration-api": ("administration?tab=api", 1280, 720, "light", None),
    "administration-logs": ("administration?tab=logs", 1280, 720, "light", None),
    "login": ("login", 1280, 720, "light", None),
}


async def shoot(names):
    from playwright.async_api import async_playwright

    IMAGES.mkdir(parents=True, exist_ok=True)
    serve(demo_app(), PORT)
    serve(demo_app(auth=True), PORT + 1)
    serve(demo_app(auth=True, mcp=True), PORT + 2)
    async with async_playwright() as p:
        # CHROMIUM: a Chromium already installed (else the one of `playwright install chromium`)
        browser = await p.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
        for name in names:
            path, width, height, theme, action = SHOTS[name]
            page = await browser.new_page(
                viewport={"width": width, "height": height}, device_scale_factor=2, locale="en-US", timezone_id="Europe/Paris"
            )
            await page.add_init_script(f"localStorage.setItem('kp-theme', '{theme}')")
            port = PORT + {"login": 1, "administration-api": 2}.get(name, 0)
            if name == "administration-api":
                await page.set_extra_http_headers({"Authorization": "Basic " + base64.b64encode(b"admin:demo").decode()})
            await page.goto(f"http://127.0.0.1:{port}/{path}")
            if action == "detail":
                await page.click('[data-app="k3s/immich"] [data-detail]')
                await page.wait_for_selector("#detail .detail")
            elif action in ("confirm", "confirm-data"):
                app = "k3s/immich" if action == "confirm" else "lab/gitea"
                await page.click(f'[data-app="{app}"] [role=switch]')
                await page.wait_for_selector("[role=switch][data-armed]")
            elif action == "hover":
                await page.hover('.block[data-app="k3s/immich"]')
            elif action == "placement":
                await page.hover('.off-row[data-app="k3s/jellyfin"] .state')
            elif action in ("agenda", "table"):
                await page.click(f'[data-plan-view="{action}"]')
            await page.wait_for_timeout(300)
            await page.screenshot(path=str(IMAGES / f"{name}.png"))
            await page.close()
            print(f"docs/images/{name}.png")
        await browser.close()


if __name__ == "__main__":
    if "--serve" in sys.argv:
        uvicorn.run(demo_app(), port=PORT)
    else:
        asyncio.run(shoot([a for a in sys.argv[1:] if a in SHOTS] or list(SHOTS)))
