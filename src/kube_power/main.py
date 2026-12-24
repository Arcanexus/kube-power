"""Entrypoint: settings, clusters, state cache, web app on 8080 and metrics on 9090 (python -m kube_power.main)."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI
from kubernetes import client

from kube_power import __version__, logger
from kube_power.auth import Authenticator, keep_auth_secret
from kube_power.clusters import ClusterRegistry, current_namespace
from kube_power.config import Settings, load_settings
from kube_power.history import History
from kube_power.metrics import metrics_app
from kube_power.state import EventHub, StateCache
from kube_power.web.app import create_app

log = logging.getLogger(__name__)
WEB_PORT, METRICS_PORT = 8080, 9090
SERVER = {"host": "0.0.0.0", "log_config": None, "access_log": False}


@dataclass
class Built:
    app: FastAPI
    metrics: FastAPI
    cache: StateCache
    history: History | None
    auth: Authenticator | None
    core: client.CoreV1Api | None
    namespace: str


def build(settings: Settings, registry: ClusterRegistry | None = None) -> Built:
    """Everything kube-power runs, wired (blocking: discovers the clusters)."""
    registry = registry or ClusterRegistry(settings.clusters)
    cache = StateCache(registry, settings, EventHub())
    cache.attach()
    local = registry.local_client()
    core = client.CoreV1Api(local) if local is not None else None
    namespace = os.environ.get("KUBE_POWER_NAMESPACE") or current_namespace()
    # kube-power never stops itself, whatever its Application is called
    settings.protected_namespaces = list(dict.fromkeys([*settings.protected_namespaces, namespace]))
    history = History(core, namespace, settings.history_size) if core is not None else None
    auth = Authenticator(settings.auth) if settings.auth.enabled else None
    app = create_app(settings, cache, history, auth=auth)
    return Built(app, metrics_app(settings, cache, auth), cache, history, auth, core, namespace)


def web_config(app: FastAPI, settings: Settings) -> uvicorn.Config:
    """The web port: the forwarded headers (https, address of the client) are followed from the trusted proxies only."""
    proxies = settings.trusted_proxies
    trusted = "*" if "*" in proxies else proxies
    return uvicorn.Config(app, port=WEB_PORT, proxy_headers=True, forwarded_allow_ips=trusted, **SERVER)


async def serve(settings: Settings, registry: ClusterRegistry | None = None, logs: logger.LogBuffer | None = None) -> None:
    built = await asyncio.to_thread(build, settings, registry)
    built.app.state.logs = logs or built.app.state.logs
    log.info(
        "kube-power %s started: %d cluster(s), UI on %d, metrics on %d",
        __version__,
        len(built.cache.clusters()),
        WEB_PORT,
        METRICS_PORT,
    )
    log.info(
        "protected apps: %s; %d schedule rule(s), %d notification target(s), login %s",
        ", ".join(settings.protected),
        len(settings.schedules.rules),
        len(settings.notifications.targets),
        "on" if settings.auth.enabled else "off",
    )
    web = uvicorn.Server(web_config(built.app, settings))
    metrics = uvicorn.Server(uvicorn.Config(built.metrics, port=METRICS_PORT, **SERVER))
    tasks = [web.serve(), metrics.serve()]
    if built.auth is not None:
        tasks.append(keep_auth_secret(built.core, built.namespace, built.auth))
    await asyncio.gather(*tasks)


def main() -> None:
    settings = load_settings()
    logs = logger.setup(settings.logs.level, settings.logs.format)
    asyncio.run(serve(settings, logs=logs))


if __name__ == "__main__":  # pragma: no cover
    main()
