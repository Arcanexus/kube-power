"""What the Administration page shows (adapted from kube-tower's settings_sections): the configuration in use, value
by value and as YAML, the clusters and the API keys. Read only, and never a secret: see HIDDEN."""

from __future__ import annotations

import dataclasses
import os
import re
from urllib.parse import urlsplit, urlunsplit

import yaml
from fastapi import Request

from kube_power.clusters import current_namespace
from kube_power.config import DEFAULT_PROTECTED, ApiKey, Settings, _camel
from kube_power.logger import LogLine
from kube_power.web import api, login

TABS = {"settings": "settings", "clusters": "server", "api": "key", "logs": "list"}  # tab: its icon

MASK = "••••••"
# Values that are, or may hold, a secret: where the notifications go (whoever knows an ntfy topic reads it), what is
# read from the SSO Secret, and the headers sent to Prometheus. Passwords, keys and tokens are never in the settings:
# only the file or the env var they are read from.
HIDDEN = {("NotificationTarget", f) for f in ("url", "topic", "chat_id")} | {("OidcSettings", "client_id")}
HIDDEN_VALUES = {("PrometheusSettings", "headers")}  # the names are shown, not the values
DURATIONS = {"timeouts.stop", "timeouts.start", "auth.sessionDuration", "clusters.requestTimeout"}


def _without_credentials(value: str) -> str:
    """A URL without what may be a secret in it: user:password@, and the values after `?`."""
    if not re.match(r"[a-zA-Z][\w+.-]*://", value):
        return value
    try:
        url = urlsplit(value)
    except ValueError:
        return MASK
    netloc = f"{MASK}@{url.netloc.rpartition('@')[2]}" if "@" in url.netloc else url.netloc
    return urlunsplit((url.scheme, netloc, url.path, MASK if url.query else "", ""))


def shown(value):
    """The settings as the YAML file writes them (camelCase keys, names of the users kept), secrets masked."""
    if dataclasses.is_dataclass(value):
        kind, found = type(value).__name__, {}
        for f in dataclasses.fields(value):
            item = getattr(value, f.name)
            if (kind, f.name) in HIDDEN:
                item = MASK if item not in ("", None) else ""
            elif (kind, f.name) in HIDDEN_VALUES:
                item = dict.fromkeys(item, MASK)
            found[_camel(f.name)] = shown(item)
        return found
    if isinstance(value, dict):
        return {str(k): shown(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [shown(v) for v in value]
    return _without_credentials(value) if isinstance(value, str) else value


def _compact(value):
    """Without the keys left empty: an item of a list says only what was written."""
    return {k: v for k, v in value.items() if v not in ("", None, [], {})} if isinstance(value, dict) else value


def _flatten(data: dict, prefix: str = "") -> list[tuple[str, object]]:
    rows = []
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        rows += _flatten(value, path) if isinstance(value, dict) and value else [(path, value)]
    return rows


def _duration(seconds: int) -> str:
    """As in the YAML file: 300 → 5m."""
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _lines(key: str, value) -> list[str]:
    """What the page writes for a value: a line, one per item for a list of rules or users, none when it is empty."""
    if value in ("", None) or value == [] or value == {}:
        return []
    if key in DURATIONS:
        return [_duration(value)]
    if isinstance(value, bool):
        return ["true" if value else "false"]
    if isinstance(value, list):
        if isinstance(value[0], dict):
            return [_yaml(_compact(item), flow=True) for item in value]
        return [", ".join(map(str, value))]
    return [str(value)]


def _yaml(data, flow: bool = False) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=flow, width=1000).strip()


def _defaults(settings: Settings) -> dict[str, object]:
    """The value of each key without any configuration, what kube-power always adds included."""
    default = Settings()
    default.protected = list(DEFAULT_PROTECTED)
    # its own namespace is added at startup (main.py): not a choice of the configuration
    always = {default.clusters.argocd.namespace, os.environ.get("KUBE_POWER_NAMESPACE") or current_namespace()}
    default.protected_namespaces = [n for n in settings.protected_namespaces if n in always]
    return dict(_flatten(shown(default)))


def sections(settings: Settings) -> list[tuple[str, list[tuple[str, list[str], bool]]]]:
    """(section, [(key, lines, changed from the default)]) in the order of the file, the lone keys first."""
    current, default = shown(settings), _defaults(settings)
    groups = [("general", {k: v for k, v in current.items() if not isinstance(v, dict)})]
    groups += [(k, {k: v}) for k, v in current.items() if isinstance(v, dict)]
    found = []
    for name, data in groups:
        rows = []
        for key, value in _flatten(data):
            lines = _lines(key, value)
            # a key of an override, a role or an operator has no default to compare with: shown when it says something
            if key in default or lines:
                rows.append((key, lines, value != default[key] if key in default else True))
        found.append((name, rows))
    return found


def as_yaml(settings: Settings) -> str:
    return _yaml(shown(settings))


def clusters(request: Request) -> list[dict]:
    """Every declared cluster the user sees: where it comes from, whether it answers now, its Argo CD and Prometheus."""
    cache = api._cache(request)
    found = []
    for status in cache.registry.statuses():
        if not login.sees(status.name):
            continue
        known = status.name in cache.stores  # else its Secret cannot be read or used
        reachable, error = cache.reachable(status.name) if known else (False, status.message or "")
        override = cache.settings.clusters.for_cluster(status.name)
        found.append(
            {
                "name": status.name,
                "server": _without_credentials(status.server),
                "source": status.source,
                "version": status.version or "",
                "reachable": reachable,
                "error": error,
                "apps": len(cache.apps([status.name])) if known else 0,
                "argocd": _without_credentials(override.argocd.url),
                "prometheus": _without_credentials(override.prometheus.url),
            }
        )
    return found


def permission(tab: str) -> str:
    """What a tab needs: the logs have a permission of their own."""
    return "logs" if tab == "logs" else "settings"


def tabs() -> dict[str, str]:
    """The tabs the user of the request may open, with their icon."""
    return {tab: icon for tab, icon in TABS.items() if login.can(permission(tab))}


def log_lines(request: Request, after: int = 0) -> list[LogLine]:
    """The lines kept since a number. Someone limited to some clusters only gets the ones about a cluster they see: the
    others may name another cluster."""
    lines = request.app.state.logs.since(after)
    if login.visible_clusters() is None:
        return lines
    return [line for line in lines if (cluster := line.fields.get("cluster")) and login.sees(cluster)]


def api_keys(request: Request) -> list[tuple[ApiKey, str]]:
    """The keys of auth.apiKeys and their state (ok, expired, missing, format), never their value."""
    auth = getattr(request.app.state, "auth", None)  # none while the login is off
    return [(key, auth.api_key_state(key)) for key in auth.settings.api_keys] if auth else []


def mcp(request: Request) -> dict:
    """What a client of the MCP server needs: its address and how to add it to Claude Code. No address while it is off."""
    settings = request.app.state.cache.settings
    if not settings.mcp.enabled:
        return {}
    address, oauth = (settings.auth.url or str(request.base_url)).rstrip("/") + "/mcp", settings.mcp.oauth
    add = "claude mcp add --transport http"
    commands = [f'{add} kube-power {address} --header "X-API-Key: $KEY"']
    if oauth.enabled:
        commands.append(f"{add} --client-id {oauth.client_id} --callback-port 3118 kube-power {address}")
    return {"address": address, "oauth": oauth, "commands": commands}
