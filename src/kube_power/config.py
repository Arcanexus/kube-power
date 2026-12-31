"""Settings of kube-power, read from a YAML file (mounted from a ConfigMap) and env vars.

Adapted from kube-tower's config.py: same format (one YAML file, camelCase keys, durations such as `5m`,
unknown keys rejected), same `clusters` and `auth` sections. Secrets (passwords, API keys, Prometheus
headers) are never stored in the ConfigMap: they are read from files (mounted Secrets) or env vars.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import re
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, get_args, get_origin, get_type_hints
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from cronsim import CronSim, CronSimError

from kube_power import logger, selectors

DEFAULT_CONFIG_PATH = "/etc/kube-power/config.yaml"
_DURATION_RE = re.compile(r"^(\d+)([smhd]?)$")
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}

# Apps that can never be turned off, whatever the config says: Argo CD and kube-power itself. The config adds
# the other ones everything depends on (identity provider, ingress, external-secrets, storage drivers...).
DEFAULT_PROTECTED = ("argocd", "kube-power")
# Workloads an operator recipe can name as the operator (scaled to 0 first, back last).
OPERATOR_KINDS = ("Deployment", "StatefulSet")

# Private networks: where an ingress controller reaches the pod from.
PRIVATE_NETWORKS = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "::1/128", "fc00::/7")

# Format of the API keys: a prefix that says what they are (secret scanners can look for it) and at least 32
# random characters. Make one with: echo "kp_$(openssl rand -hex 32)"
API_KEY_PREFIX = "kp_"
API_KEY_FORMAT = re.compile(r"kp_[A-Za-z0-9_-]{32,256}")
API_KEY_FORMAT_TEXT = "kp_ followed by 32 to 256 letters, digits, - or _ (e.g. kp_$(openssl rand -hex 32))"


def parse_duration(value: str | int) -> int:
    """Convert `30s`, `15m`, `6h`, `1d` or a number of seconds to seconds."""
    if isinstance(value, int):
        return value
    match = _DURATION_RE.match(str(value).strip())
    if not match:
        raise ValueError(f"invalid duration: {value!r}")
    return int(match[1]) * _UNITS[match[2]]


def check_api_key(key: str) -> str:
    """Empty when the key has the format of kube-power API keys, else what is wrong with it."""
    if API_KEY_FORMAT.fullmatch(key):
        return ""
    return f"not a kube-power API key: expected {API_KEY_FORMAT_TEXT}"


@dataclass
class LogsSettings:
    level: str = "INFO"
    format: str = "json"  # json (one object per line) or text (coloured, to read with kubectl logs)


@dataclass
class ArgocdSettings:
    """Where the Applications of a cluster live, and the Argo CD UI they link to."""

    # Namespace of the Application objects.
    namespace: str = "argocd"
    # Argo CD UI, e.g. https://argocd.example.com: each app links to <url>/applications/<namespace>/<app>.
    url: str = ""
    # Registered cluster running the Argo CD that manages this cluster (a central Argo CD). Empty: the
    # cluster's own Argo CD. With a central one, its Applications are filtered by spec.destination.
    cluster: str = ""


@dataclass
class PrometheusSettings:
    """The Prometheus giving the used memory (RSS) and the 7-day peaks of a cluster (optional).

    Adapted from kube-tower's resources.prometheus (same keys)."""

    url: str = ""  # e.g. http://prometheus-operated.monitoring:9090; empty: no RSS memory, no 7-day peaks
    # One Prometheus for several clusters: the label that tells them apart (e.g. cluster), and its value for
    # this cluster (empty: the name of the cluster in kube-power).
    cluster_label: str = ""
    cluster_value: str = ""
    # The Authorization header sent to Prometheus (e.g. "Bearer <token>"), read from an env var or a file
    # (mounted Secret), never written in the ConfigMap.
    auth_header_env: str = ""
    auth_header_file: str = ""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class ClusterOverride:
    """Settings of one cluster, by name, replacing clusters.argocd and clusters.prometheus for it."""

    argocd: ArgocdSettings = field(default_factory=ArgocdSettings)
    prometheus: PrometheusSettings = field(default_factory=PrometheusSettings)


@dataclass
class ClustersSettings:
    in_cluster: bool = True
    in_cluster_name: str = "in-cluster"
    # Namespace where cluster secrets live; empty means the pod's own namespace.
    namespace: str = ""
    # Cluster secrets of that namespace, read by name whatever their labels (`get` on these Secrets only).
    secret_names: list[str] = field(default_factory=list)
    # Also list the Secrets of that namespace carrying secretLabelSelector. Listing needs `list` on
    # secrets, which reads every Secret of the namespace (RBAC cannot filter on labels): off by default.
    list_secrets: bool = False
    secret_label_selector: str = "power.arcanexus.com/secret-type=cluster"
    # Also reuse Argo CD cluster secrets (label argocd.argoproj.io/secret-type=cluster).
    use_argocd_secrets: bool = False
    argocd_namespace: str = "argocd"
    # Argo CD cluster secrets read by name. Empty: they are listed, which reads every Secret of the
    # Argo CD namespace (argocd-secret, repository credentials...).
    argocd_secret_names: list[str] = field(default_factory=list)
    request_timeout: int = 30
    # Commands that kubeconfig exec plugins may run, as written in the kubeconfig. Empty: exec plugins are
    # refused (a cluster Secret could run any command).
    exec_commands: list[str] = field(default_factory=list)
    # Labels naming the node group of a node (Nodes view), the first one found wins.
    node_pool_labels: list[str] = field(
        default_factory=lambda: [
            "eks.amazonaws.com/nodegroup",
            "cloud.google.com/gke-nodepool",
            "kubernetes.azure.com/agentpool",
            "karpenter.sh/nodepool",
            "node.kubernetes.io/pool",
        ]
    )
    # Where the Applications of each cluster live and its Prometheus: these defaults, or `overrides` by name.
    argocd: ArgocdSettings = field(default_factory=ArgocdSettings)
    prometheus: PrometheusSettings = field(default_factory=PrometheusSettings)
    overrides: dict[str, ClusterOverride] = field(default_factory=dict)

    def for_cluster(self, name: str) -> ClusterOverride:
        """The Argo CD and Prometheus settings of a cluster: its override, else the defaults."""
        return self.overrides.get(name) or ClusterOverride(argocd=self.argocd, prometheus=self.prometheus)


@dataclass
class OperatorRecipe:
    """How to stop an app managed by an operator (AWX, Ascender...): the operator first, then everything it
    created in `namespaces`; on start, StatefulSets (databases) first, then Deployments, then the operator."""

    namespaces: list[str] = field(default_factory=list)
    operator_kind: str = "Deployment"
    # Namespace of the operator workload; empty: the first of `namespaces`.
    operator_namespace: str = ""
    # Label selector of the operator workload (e.g. control-plane=controller-manager); empty: the
    # workloads of the Application's own resources of that kind in the operator namespace.
    operator_selector: str = ""
    # Stop refused while a pod of `namespaces` matches this label selector (a key alone: any value), e.g. ansible-awx-job-id
    # for a running automation job.
    block_if_pods: str = ""


@dataclass
class Timeouts:
    stop: int = 300  # until the last pod of the app is gone
    start: int = 600  # until the Application is Synced and Healthy


# What a role may do besides looking at the pages: each action of the UI and the API needs one permission,
# the Logs and Settings tabs of the Administration need theirs. `*` gives every permission.
PERMISSIONS = ("power", "profiles", "logs", "settings")
# Built-in roles: `readonly` sees everything and changes nothing, `admin` may do everything. auth.roles adds others.
BUILTIN_ROLES: dict[str, tuple[str, ...]] = {"readonly": (), "admin": PERMISSIONS}


@dataclass
class RoleSettings:
    """A role of auth.roles: what its users may do besides looking at the pages, and the clusters they see."""

    permissions: list[str] = field(default_factory=list)
    # Names of the clusters its users see, fnmatch patterns (prod-*): empty, every cluster.
    clusters: list[str] = field(default_factory=list)


@dataclass
class LocalUser:
    """A local account (like the `accounts` of Argo CD). Its password is read from a file (mounted Secret) or an
    env var at each login, never written in the ConfigMap: a new password applies without restart."""

    name: str
    role: str = "readonly"
    password_file: str = ""
    password_env: str = ""


@dataclass
class ApiKey:
    """A key for scripts and home dashboards (Homepage...), sent as `X-API-Key: <key>` or `Authorization: Bearer
    <key>`. Like the passwords, the key is read from a file (mounted Secret) or an env var at each request, never
    written in the ConfigMap: a new key applies without restart."""

    name: str
    role: str = "readonly"
    key_file: str = ""
    key_env: str = ""
    # Last day the key works (2027-06-30: until the end of that day, UTC) or an exact time (2027-06-30T12:00:00Z).
    # Empty: it never expires.
    expires: str = ""

    def expires_at(self) -> dt.datetime | None:
        """When the key stops working, None when it never expires. Raises ValueError on a value that is no date."""
        value = self.expires
        if value in ("", None):
            return None
        if isinstance(value, dt.datetime):
            parsed = value
        elif isinstance(value, dt.date):  # YAML reads 2027-06-30 as a date
            return dt.datetime.combine(value + dt.timedelta(days=1), dt.time(), dt.UTC)
        else:
            text = str(value).strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                return dt.datetime.combine(dt.date.fromisoformat(text) + dt.timedelta(days=1), dt.time(), dt.UTC)
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


@dataclass
class OidcSettings:
    """Single sign-on with an OpenID Connect provider (Dex, Authentik, Keycloak, Entra ID, Okta...), the
    authorization code flow with PKCE. kube-power is a confidential client of the provider."""

    # Shown on the login button: "Log in with <name>".
    name: str = "SSO"
    issuer: str = ""  # e.g. https://auth.example.com/application/o/kube-power/ (empty: no SSO)
    client_id: str = ""
    client_id_env: str = "KUBE_POWER_OIDC_CLIENT_ID"  # read when client_id is empty (the chart sets it)
    client_secret_file: str = ""
    client_secret_env: str = "KUBE_POWER_OIDC_CLIENT_SECRET"
    scopes: list[str] = field(default_factory=lambda: ["openid", "profile", "email", "groups"])
    # Claims of the ID token (or of the userinfo endpoint) naming the user and listing their groups.
    username_claim: str = "preferred_username"
    groups_claim: str = "groups"
    # Roles from the groups: admin for adminGroups, readonly for readonlyGroups, the roles of roleGroups, else
    # defaultRole ("" refuses the users in none of these groups).
    admin_groups: list[str] = field(default_factory=list)
    readonly_groups: list[str] = field(default_factory=list)
    # Any role (built-in or of auth.roles) from the groups: {role: [groups]}. A user in the groups of several
    # roles gets the permissions of all of them.
    role_groups: dict[str, list[str]] = field(default_factory=dict)
    default_role: str = "readonly"
    # CA certificates (PEM file) of a provider with a private CA, in addition to the public ones.
    ca_file: str = ""
    # Where kube-power itself reaches the provider, when not at the issuer URL (e.g. the Dex of the chart:
    # http://kube-power-dex:5556/api/dex): the metadata, token and userinfo requests go there.
    provider_url: str = ""


@dataclass
class AuthSettings:
    """Login on the UI and the API (off by default: anyone who reaches kube-power can use it)."""

    enabled: bool = False
    # Built-in `admin` account, its password in the auth Secret (`admin.password`, generated when missing).
    admin: bool = True
    users: list[LocalUser] = field(default_factory=list)
    # Keys for scripts and home dashboards, each with a role and an optional expiration (see ApiKey).
    api_keys: list[ApiKey] = field(default_factory=list)
    # Roles besides readonly and admin, by name: given to local users (users[].role) and OIDC groups (roleGroups).
    roles: dict[str, RoleSettings] = field(default_factory=dict)
    # Role of the visitors who are not logged in: "" (they must log in), readonly or a role of `roles`.
    anonymous_role: str = ""
    session_duration: int = 24 * 3600
    # Secret holding `admin.password` and `session.key` (the key signing the sessions), in the namespace of
    # kube-power: created with random values when missing. Mounted in secretDir by the chart, also read from
    # the Kubernetes API at startup.
    secret_name: str = "kube-power-auth"
    secret_dir: str = "/etc/kube-power/auth"
    # /metrics stays open for Prometheus; false: it needs a login too (Basic auth of a local user).
    metrics_public: bool = True
    # URL users open kube-power with, e.g. https://kube-power.example.com/ (with its sub-path): needed by the SSO,
    # whose provider sends users back to <url>auth/callback.
    url: str = ""
    oidc: OidcSettings = field(default_factory=OidcSettings)
    # Dex served by kube-power on <url>api/dex, like Argo CD (Helm chart: dex.enabled): the address of the Dex
    # Service, e.g. http://kube-power-dex:5556. Empty: no Dex behind kube-power.
    dex_url: str = ""

    @property
    def role_names(self) -> list[str]:
        return [*BUILTIN_ROLES, *self.roles]

    def permissions(self, roles: list[str] | tuple[str, ...]) -> frozenset[str]:
        """What users with these roles may do: the permissions of all of them (unknown roles give nothing)."""
        granted: set[str] = set()
        for role in roles:
            granted |= set(
                BUILTIN_ROLES[role] if role in BUILTIN_ROLES else self.roles[role].permissions if role in self.roles else ()
            )
        return frozenset(PERMISSIONS) if "*" in granted else frozenset(granted)

    def clusters(self, roles: list[str] | tuple[str, ...]) -> tuple[str, ...] | None:
        """Patterns of the clusters users with these roles see, None for every cluster: a role without
        `clusters` (readonly, admin included) shows them all, otherwise the patterns of all the roles add up."""
        patterns: list[str] = []
        for role in roles:
            if role in BUILTIN_ROLES or (role in self.roles and not self.roles[role].clusters):
                return None
            if role in self.roles:
                patterns += self.roles[role].clusters
        return tuple(dict.fromkeys(patterns))


@dataclass
class ScheduleRule:
    """Turns apps off or on at given times (schedule.py)."""

    name: str = ""
    action: str = ""  # stop or start
    # Five fields: minute, hour, day of the month, month, day of the week. Besides the usual syntax: names (MON-FRI),
    # FRI#1 (the first Friday of the month), 5L (the last one), L (the last day of the month).
    cron: str = ""
    # Instead of cron: once, at that date and time ("2026-12-24 20:00", in the time zone of the rule).
    at: str = ""
    # When the period ends, written like the start: a crontab, or a date and time. Empty: the rule is a moment, and
    # holds nothing.
    until: str = ""
    timezone: str = ""  # empty: schedules.timezone
    # Which apps, by patterns (lab-*): a value of each list given must match, and at least one list is needed.
    apps: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    clusters: list[str] = field(default_factory=list)
    # false: leave what someone did by hand (a start only turns on what a rule turned off, and an app left in error
    # or interrupted by someone is theirs to look at).
    force: bool = True
    paused: bool = False


@dataclass
class SchedulesSettings:
    timezone: str = "Europe/Paris"
    rules: list[ScheduleRule] = field(default_factory=list)


@dataclass
class NotificationTarget:
    """Where the problems are sent (notify.py). The secrets are read from files (mounted Secrets) at each send."""

    name: str = ""
    type: str = ""  # one of NOTIFICATION_TYPES
    url: str = ""  # ntfy: the server; webhook: where to POST; telegram: another Bot API server than Telegram's
    url_file: str = ""  # discord and webhook: a URL that is a secret
    topic: str = ""  # ntfy
    chat_id: str | int = ""  # telegram
    token_file: str = ""  # ntfy, telegram (of the bot) and webhook
    priorities: dict[str, int] = field(default_factory=dict)  # ntfy: the ones that differ from NTFY_PRIORITIES


# How loud ntfy is for each kind of message, from 1 (silent) to 5 (urgent). An app that did not come back is the worst one.
NTFY_PRIORITIES = {"start": 5, "stop": 4, "unreachable": 4, "skipped": 3, "test": 3}

# type: (the keys it needs, the ones it may have). A tuple in the first: one of them, not both.
NOTIFICATION_TYPES: dict[str, tuple[tuple, tuple]] = {
    "ntfy": (("url", "topic"), ("token_file", "priorities")),
    "discord": (("url_file",), ()),
    "telegram": (("token_file", "chat_id"), ("url",)),
    "webhook": ((("url", "url_file"),), ("token_file",)),
}


@dataclass
class NotificationsSettings:
    language: str = "en"
    targets: list[NotificationTarget] = field(default_factory=list)


@dataclass
class McpOauthSettings:
    """OAuth 2 on /mcp: the AI client sends the person to the provider of the login, and kube-power checks the token it
    gets there (web/oauth.py). The roles come from the groups, with the rules of auth.oidc."""

    enabled: bool = False
    # Client of its own in the provider (public, with PKCE): a token made for another client is refused.
    client_id: str = ""
    # Its issuer when it is not the one of auth.oidc: Authentik gives one to each application.
    issuer: str = ""
    # true: these logins may also stop and start apps, when the role of the person allows it. false: they only read.
    power: bool = False


@dataclass
class McpSettings:
    """The MCP server on /mcp, for an AI (web/mcp.py). Needs the login: a caller is known by its API key."""

    enabled: bool = False
    oauth: McpOauthSettings = field(default_factory=McpOauthSettings)


@dataclass
class Settings:
    logs: LogsSettings = field(default_factory=LogsSettings)
    # Names of Applications that never get a switch, added to argocd and kube-power.
    protected: list[str] = field(default_factory=list)
    # Namespaces whose apps never get a switch, whatever their Application is called: Argo CD's namespaces
    # and kube-power's own are always added.
    protected_namespaces: list[str] = field(default_factory=list)
    # Names or patterns of the apps that lose data when they stop (a database in an emptyDir): their switch says so.
    loses_data: list[str] = field(default_factory=list)
    # Operator recipes, by Application name.
    operators: dict[str, OperatorRecipe] = field(default_factory=dict)
    timeouts: Timeouts = field(default_factory=Timeouts)
    # Actions kept in the kube-power-history ConfigMap.
    history_size: int = 100
    # Stops and starts at given times.
    schedules: SchedulesSettings = field(default_factory=SchedulesSettings)
    # Who to tell when a stop or a start fails, or when a rule gives up.
    notifications: NotificationsSettings = field(default_factory=NotificationsSettings)
    # Addresses or networks whose X-Forwarded-Proto and X-Forwarded-For are believed (the ingress controller): they say
    # whether the browser uses https and who logs in. "*": anyone.
    trusted_proxies: list[str] = field(default_factory=lambda: list(PRIVATE_NETWORKS))
    clusters: ClustersSettings = field(default_factory=ClustersSettings)
    auth: AuthSettings = field(default_factory=AuthSettings)
    mcp: McpSettings = field(default_factory=McpSettings)


def _camel_to_snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _build(cls: type, data: dict[str, Any]) -> Any:
    hints = get_type_hints(cls)
    known = {f.name for f in fields(cls)}
    kwargs: dict[str, Any] = {}
    for key, value in (data or {}).items():
        attr = _camel_to_snake(key)
        if attr not in known:
            raise ValueError(f"unknown setting {key!r} in section {cls.__name__}")
        hint = hints[attr]
        if is_dataclass(hint):
            kwargs[attr] = _build(hint, value)
        elif get_origin(hint) is list and get_args(hint) and is_dataclass(get_args(hint)[0]):
            kwargs[attr] = [_build(get_args(hint)[0], item) for item in value or []]
        elif get_origin(hint) is dict and is_dataclass(get_args(hint)[1]):  # keys are names, kept as they are
            kwargs[attr] = {str(k): _build(get_args(hint)[1], item) for k, item in (value or {}).items()}
        elif hint is int and isinstance(value, str):  # durations: refreshInterval: 6h, timeout: 10m
            kwargs[attr] = parse_duration(value)
        else:
            kwargs[attr] = value
    return cls(**kwargs)


def load_settings(path: str | None = None) -> Settings:
    path = path or os.environ.get("KUBE_POWER_CONFIG", DEFAULT_CONFIG_PATH)
    data: dict[str, Any] = {}
    if Path(path).is_file():
        data = yaml.safe_load(Path(path).read_text()) or {}
    settings = _build(Settings, data)
    if level := os.environ.get("KUBE_POWER_LOG_LEVEL"):
        settings.logs.level = level
    oidc = settings.auth.oidc
    if not oidc.client_id and oidc.client_id_env:
        oidc.client_id = os.environ.get(oidc.client_id_env, "").strip()
    settings.protected = list(dict.fromkeys([*DEFAULT_PROTECTED, *settings.protected]))
    clusters = settings.clusters
    argocd = [clusters.argocd.namespace, *(o.argocd.namespace for o in clusters.overrides.values())]
    settings.protected_namespaces = list(dict.fromkeys([*argocd, *settings.protected_namespaces]))
    check_logs(settings.logs)
    check_operators(settings.operators)
    check_loses_data(settings.loses_data)
    check_limits(settings)
    check_proxies(settings.trusted_proxies)
    check_schedules(settings.schedules)
    check_notifications(settings.notifications)
    check_auth(settings.auth)
    check_mcp(settings)
    return settings


def check_logs(logs: LogsSettings) -> None:
    if str(logs.level).upper() not in logger.LEVELS:
        raise ValueError(f"logs.level {logs.level!r}: expected one of {', '.join(logger.LEVELS)}")
    if logs.format not in logger.FORMATS:
        raise ValueError(f"logs.format {logs.format!r}: expected one of {', '.join(logger.FORMATS)}")


def check_operators(operators: dict[str, OperatorRecipe]) -> None:
    """Each recipe names the namespaces it scales and an operator kind kube-power can scale."""
    for name, recipe in operators.items():
        if not recipe.namespaces:
            raise ValueError(f"operators.{name}.namespaces: list the namespaces where the operator creates its workloads")
        if recipe.operator_kind not in OPERATOR_KINDS:
            raise ValueError(
                f"operators.{name}.operatorKind {recipe.operator_kind!r}: expected one of {', '.join(OPERATOR_KINDS)}"
            )
        for key, selector in (("operatorSelector", recipe.operator_selector), ("blockIfPods", recipe.block_if_pods)):
            try:
                selectors.parse(selector)
            except ValueError as exc:
                raise ValueError(f"operators.{name}.{key}: {exc}") from None
        recipe.operator_namespace = recipe.operator_namespace or recipe.namespaces[0]


def check_loses_data(names: object) -> None:
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        raise ValueError("losesData: expected a list of app names or patterns ([speedtest-tracker, lab-*])")


def check_limits(settings: Settings) -> None:
    for key in ("stop", "start"):
        if getattr(settings.timeouts, key) <= 0:
            raise ValueError(f"timeouts.{key}: expected a positive duration (5m, 600...)")
    if settings.history_size <= 0:
        raise ValueError("historySize: expected a positive number of actions")


def check_proxies(proxies: object) -> None:
    if not isinstance(proxies, list):
        raise ValueError("trustedProxies: expected a list of addresses or networks ([10.42.0.0/16])")
    for proxy in proxies:
        try:
            if proxy != "*":
                ipaddress.ip_network(proxy if isinstance(proxy, str) else "")
        except ValueError:
            raise ValueError(f'trustedProxies {proxy!r}: expected an address, a network (10.42.0.0/16) or "*"') from None


def _check_zone(key: str, name: object) -> None:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        raise ValueError(f"{key} {name!r}: unknown time zone, expected a name such as Europe/Paris or UTC") from None


def _check_cron(key: str, cron: object) -> None:
    if not isinstance(cron, str) or len(cron.split()) != 5:
        raise ValueError(
            f'{key} {cron!r}, expected five fields between quotes (minute hour day month weekday), e.g. "0 23 * * MON-FRI"'
        )
    try:
        next(CronSim(cron, dt.datetime.now(dt.UTC)))
    except (CronSimError, StopIteration) as exc:
        raise ValueError(f"{key} {cron!r} is not a crontab expression: {exc}") from None


def local_time(value: object, zone: str) -> dt.datetime:
    """A date and time of the config ("2026-12-24 20:00") in its time zone, in UTC. Like cronsim: a time the clocks skip
    is the minute after the change, a time they repeat is the first one."""
    # without quotes, YAML reads some of them by itself; one with only a date has no time
    time = (
        value if isinstance(value, dt.datetime) else dt.datetime.strptime(str(value).strip().replace("T", " "), "%Y-%m-%d %H:%M")
    )
    if time.tzinfo or time.second or time.microsecond:
        raise ValueError("a date and a time to the minute, without an offset")
    found = time.replace(tzinfo=ZoneInfo(zone)).astimezone(dt.UTC)
    there = found.astimezone(ZoneInfo(zone))
    if there.replace(tzinfo=None) != time:
        while (found - dt.timedelta(minutes=1)).astimezone(ZoneInfo(zone)).utcoffset() == there.utcoffset():
            found -= dt.timedelta(minutes=1)
    return found


def _check_date(key: str, value: object, zone: str) -> dt.datetime:
    try:
        return local_time(value, zone)
    except (ValueError, OverflowError):
        raise ValueError(
            f'{key} {str(value)!r}, expected a date and a time between quotes, e.g. "2026-12-24 20:00" (no offset: see timezone)'
        ) from None


def check_schedules(schedules: SchedulesSettings) -> None:
    """Each rule has a name of its own, an action, a time that exists and something to act on."""
    _check_zone("schedules.timezone", schedules.timezone)
    names = [r.name for r in schedules.rules]
    if not all(isinstance(n, str) and n for n in names) or len(set(names)) != len(names):
        raise ValueError("schedules.rules: give each rule a name, and each name once")
    for rule in schedules.rules:
        key = f"schedules.rules {rule.name!r}"
        if rule.action not in ("stop", "start"):
            raise ValueError(f"{key}: action {rule.action!r}, expected stop or start")
        if rule.timezone:
            _check_zone(f"{key}: timezone", rule.timezone)
        if rule.at != "":
            if rule.cron != "":
                raise ValueError(f"{key}: cron (it repeats) or at (once), not both")
            start = _check_date(f"{key}: at", rule.at, rule.timezone or schedules.timezone)
            if rule.until != "" and _check_date(f"{key}: until", rule.until, rule.timezone or schedules.timezone) <= start:
                raise ValueError(f"{key}: until {str(rule.until)!r} is not after at {str(rule.at)!r}")
        else:
            _check_cron(f"{key}: cron", rule.cron)
        if rule.at == "" and rule.until != "":
            _check_cron(f"{key}: until", rule.until)
            if rule.until.split() == rule.cron.split():
                raise ValueError(f"{key}: until is the same as cron, the period would never end")
        targets = (rule.apps, rule.categories, rule.clusters)
        if any(not isinstance(t, list) or not all(isinstance(v, str) for v in t) for t in targets):
            raise ValueError(f"{key}: apps, categories and clusters are each a list of names ([immich, lab-*])")
        if not any(targets):
            raise ValueError(f'{key}: say which apps with apps, categories or clusters (apps: ["*"] for all of them)')
        if not isinstance(rule.force, bool) or not isinstance(rule.paused, bool):
            raise ValueError(f"{key}: force and paused are true or false, without quotes")


def _camel(name: str) -> str:
    return re.sub(r"_(\w)", lambda m: m[1].upper(), name)


def check_notifications(notifications: NotificationsSettings) -> None:
    """Each target has a name of its own, a known type and the keys of that type. The errors never show a value: it
    may be a secret written at the wrong place."""
    from kube_power.web.i18n import LOCALES  # here: a language is a file of texts, and i18n is a module of the web app

    if notifications.language not in LOCALES:
        raise ValueError(f"notifications.language {notifications.language!r}, expected one of {', '.join(LOCALES)}")
    names = [t.name for t in notifications.targets]
    if not all(isinstance(n, str) and n for n in names) or len(set(names)) != len(names):
        raise ValueError("notifications.targets: give each target a name, and each name once")
    for target in notifications.targets:
        key = f"notifications.targets {target.name!r}"
        if target.type not in NOTIFICATION_TYPES:
            raise ValueError(f"{key}: type {target.type!r}, expected one of {', '.join(NOTIFICATION_TYPES)}")
        needed, optional = NOTIFICATION_TYPES[target.type]
        given = [
            f.name for f in fields(target) if f.name not in ("name", "type") and getattr(target, f.name) not in ("", None, {})
        ]
        for need in needed:
            choice = need if isinstance(need, tuple) else (need,)
            if len([k for k in choice if k in given]) != 1:
                raise ValueError(f"{key}: {target.type} needs {' or '.join(map(_camel, choice))}")
        known = {k for need in needed for k in (need if isinstance(need, tuple) else (need,))} | set(optional)
        if extra := [_camel(k) for k in given if k not in known]:
            raise ValueError(f"{key}: {', '.join(extra)} is not for {target.type}")
        if target.url and not re.match(r"https?://[^/\s]+", str(target.url)):
            raise ValueError(f"{key}: url is not an http(s) URL")
        _check_priorities(key, target.priorities)


def _check_priorities(key: str, priorities: object) -> None:
    if priorities is None:
        return
    if not isinstance(priorities, dict) or any(k not in NTFY_PRIORITIES for k in priorities):
        raise ValueError(f"{key}: priorities, expected some of {', '.join(NTFY_PRIORITIES)}")
    if any(type(v) is not int or not 1 <= v <= 5 for v in priorities.values()):
        raise ValueError(f"{key}: priorities, expected numbers from 1 (silent) to 5 (urgent)")


def check_auth(auth: AuthSettings) -> None:
    """Roles of the users known, and someone able to log in when the login is on."""
    if clash := [r for r in auth.roles if r in BUILTIN_ROLES]:
        raise ValueError(f"auth.roles {', '.join(map(repr, clash))}: readonly and admin are built-in roles, choose another name")
    for name, role in auth.roles.items():
        if bad := [p for p in role.permissions if p != "*" and p not in PERMISSIONS]:
            raise ValueError(
                f"auth.roles.{name}.permissions {', '.join(map(repr, bad))}: expected * or some of {', '.join(PERMISSIONS)}"
            )
    roles = auth.role_names
    if bad := [u.name for u in auth.users if u.role not in roles]:
        raise ValueError(f"auth.users {', '.join(map(repr, bad))}: role must be one of {', '.join(roles)}")
    if auth.anonymous_role not in ("", *roles) or auth.anonymous_role == "admin":
        raise ValueError(
            f"auth.anonymousRole {auth.anonymous_role!r}: expected empty (login required), readonly or a role of auth.roles"
        )
    names = [u.name for u in auth.users] + (["admin"] if auth.admin else [])
    if len(set(names)) != len(names):
        raise ValueError("auth.users: each name once (admin is the built-in account unless auth.admin is false)")
    if bad := [k.name for k in auth.api_keys if k.role not in roles]:
        raise ValueError(f"auth.apiKeys {', '.join(map(repr, bad))}: role must be one of {', '.join(roles)}")
    keys = [k.name for k in auth.api_keys]
    if len(set(keys)) != len(keys):
        raise ValueError("auth.apiKeys: each name once")
    if bad := [k.name for k in auth.api_keys if not k.key_file and not k.key_env]:
        raise ValueError(f"auth.apiKeys {', '.join(map(repr, bad))}: set keyFile or keyEnv, where the key is read from")
    for key in auth.api_keys:
        try:
            key.expires_at()
        except (TypeError, ValueError):
            raise ValueError(
                f"auth.apiKeys {key.name!r}: expires {key.expires!r} is not a date (2027-06-30) or a time (2027-06-30T12:00:00Z)"
            ) from None
    oidc = auth.oidc
    if oidc.issuer:
        if not oidc.client_id:
            raise ValueError(
                f"auth.oidc.clientId is required with auth.oidc.issuer (or ${oidc.client_id_env}, set by the chart from the "
                "key clientId of auth.oidc.existingSecret)"
            )
        if not auth.url.startswith(("https://", "http://")):
            raise ValueError(
                "auth.url is required with auth.oidc.issuer: the URL users open kube-power with "
                "(e.g. https://kube-power.example.com/), the provider sends them back to <url>auth/callback"
            )
        if oidc.default_role not in ("", *roles):
            raise ValueError(f"auth.oidc.defaultRole {oidc.default_role!r}: expected empty or one of {', '.join(roles)}")
        if bad := [r for r in oidc.role_groups if r not in roles]:
            raise ValueError(f"auth.oidc.roleGroups {', '.join(map(repr, bad))}: expected one of {', '.join(roles)}")
    if auth.dex_url and not oidc.issuer:
        raise ValueError("auth.dexUrl: set auth.oidc.issuer to <auth.url>api/dex, the issuer of that Dex")
    if auth.enabled and not names and not oidc.issuer:
        raise ValueError("auth.enabled: no account to log in with, keep auth.admin, add auth.users or set auth.oidc")


def check_mcp(settings: Settings) -> None:
    if not isinstance(settings.mcp.enabled, bool):
        raise ValueError("mcp.enabled: expected true or false, without quotes")
    if not isinstance(settings.mcp.oauth.enabled, bool):
        raise ValueError("mcp.oauth.enabled: expected true or false, without quotes")
    if settings.mcp.enabled and not settings.auth.enabled:
        raise ValueError("mcp.enabled needs auth.enabled: /mcp is opened by an API key of auth.apiKeys")
    if settings.mcp.enabled and settings.mcp.oauth.enabled:
        check_mcp_oauth(settings.mcp.oauth, settings.auth)


def check_mcp_oauth(oauth: McpOauthSettings, auth: AuthSettings) -> None:
    if not auth.oidc.issuer:
        raise ValueError("mcp.oauth.enabled needs auth.oidc.issuer: its groups give the roles")
    if auth.dex_url:
        raise ValueError("mcp.oauth.enabled does not work with the Dex of the chart: use an API key of auth.apiKeys")
    if not oauth.client_id:
        raise ValueError("mcp.oauth.clientId is required with mcp.oauth.enabled")
    oauth.issuer = oauth.issuer or auth.oidc.issuer
    if not re.match(r"https?://[^/\s]+", str(oauth.issuer)):
        raise ValueError(f"mcp.oauth.issuer: expected a URL, not {oauth.issuer!r}")
    if oauth.client_id == auth.oidc.client_id:
        raise ValueError("mcp.oauth.clientId: create a client of its own in the provider, not the one of auth.oidc")
    if not isinstance(oauth.power, bool):
        raise ValueError("mcp.oauth.power: expected true or false, without quotes")
