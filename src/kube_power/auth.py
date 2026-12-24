"""Adapted from kube-tower's auth.py.

Login: local accounts and sessions kept in signed cookies.

A session is a cookie signed with a key (HMAC-SHA256): no session is stored, kube-power stays stateless.
The built-in `admin` password and the signing key live in one Secret, created with random values at
startup when it is missing, like the `argocd-initial-admin-secret` of Argo CD. The chart mounts it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from kubernetes import client

from kube_power.config import API_KEY_FORMAT, API_KEY_FORMAT_TEXT, PERMISSIONS, ApiKey, AuthSettings, LocalUser

log = logging.getLogger(__name__)

COOKIE = "kube_power_session"
ADMIN = "admin"
PASSWORD_KEY, SESSION_KEY, DEX_KEY = "admin.password", "session.key", "dex.clientSecret"


@dataclass(frozen=True)
class User:
    name: str
    roles: tuple[str, ...]  # readonly, admin or roles of auth.roles
    source: str = "local"  # local | oidc | anonymous | apikey
    permissions: frozenset[str] = frozenset()  # what the roles allow (config.PERMISSIONS)
    clusters: tuple[str, ...] | None = None  # patterns of the clusters the user sees, None: all of them

    @property
    def role(self) -> str:
        """The roles, as shown in the UI and the logs."""
        return ", ".join(self.roles)

    def can(self, permission: str) -> bool:
        return permission in self.permissions

    @property
    def admin(self) -> bool:
        """Every permission: the admin role or a role with `*`."""
        return self.permissions >= set(PERMISSIONS)

    def sees(self, cluster: str) -> bool:
        """The user sees this cluster: no `clusters` pattern in their roles, or one matching its name."""
        return self.clusters is None or any(fnmatchcase(cluster, p) for p in self.clusters)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def generate_secret() -> dict[str, str]:
    """Values of a new auth Secret: a random admin password, signing key and client secret of the chart's Dex."""
    return {PASSWORD_KEY: secrets.token_urlsafe(18), SESSION_KEY: secrets.token_urlsafe(48), DEX_KEY: secrets.token_urlsafe(32)}


def ensure_secret(core: client.CoreV1Api, namespace: str, name: str) -> dict[str, str]:
    """The values of the auth Secret, created with random ones when it does not exist. A Secret made by
    someone else (ExternalSecret, values of the chart) is used as it is."""
    try:
        secret = core.read_namespaced_secret(name, namespace)
        log.debug("auth Secret %s/%s found", namespace, name)
    except client.ApiException as exc:
        if exc.status != 404:
            raise
        body = client.V1Secret(
            metadata=client.V1ObjectMeta(name=name, labels={"app.kubernetes.io/part-of": "kube-power"}),
            type="Opaque",
            string_data=generate_secret(),
        )
        try:
            secret = core.create_namespaced_secret(namespace, body)
            log.info(
                "auth Secret %s/%s created: the password of the admin account is its key %s "
                "(kubectl -n %s get secret %s -o jsonpath='{.data.admin\\.password}' | base64 -d)",
                namespace,
                name,
                PASSWORD_KEY,
                namespace,
                name,
            )
        except client.ApiException as again:
            if again.status != 409:  # 409: another kube-power pod created it meanwhile
                raise
            secret = core.read_namespaced_secret(name, namespace)
    data = {k: base64.b64decode(v).decode() for k, v in (secret.data or {}).items()}
    if SESSION_KEY not in data:
        log.error("auth Secret %s/%s has no %s key: nobody can log in until it is added", namespace, name, SESSION_KEY)
    return data


class Throttle:
    """The failed logins of each address, forgotten after `window` seconds: from `tries` of them, it has to wait."""

    def __init__(self, tries: int = 10, window: float = 300, kept: int = 10_000):
        self.tries, self.window, self.kept = tries, window, kept
        self.failures: dict[str, list[float]] = {}

    def _recent(self, address: str, now: float) -> list[float]:
        return [at for at in self.failures.get(address, ()) if now - at < self.window]

    def blocked(self, address: str, now: float | None = None) -> bool:
        return len(self._recent(address, time.monotonic() if now is None else now)) >= self.tries

    def failed(self, address: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        recent = [*self._recent(address, now), now][-self.tries :]
        self.failures.pop(address, None)  # the last address to fail is the last one of the dict
        self.failures[address] = recent
        while len(self.failures) > self.kept:
            del self.failures[next(iter(self.failures))]


class Authenticator:
    """Checks passwords, session cookies and API keys."""

    def __init__(self, settings: AuthSettings):
        self.settings = settings
        # Values of the auth Secret read from the Kubernetes API at startup: used until the kubelet has mounted
        # the Secret (about a minute after it is created).
        self.fallback: dict[str, str] = {}
        self.throttle = Throttle()
        self._bad_format: set[str] = set()  # API keys whose value is in the wrong format, already logged

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def _secret(self, key: str) -> str:
        path = Path(self.settings.secret_dir) / key
        try:
            if value := path.read_text().strip():
                return value
        except OSError:
            pass
        return self.fallback.get(key, "")

    def _key(self) -> bytes:
        return self._secret(SESSION_KEY).encode()

    def user(self, name: str, roles: list[str] | tuple[str, ...], source: str = "local") -> User:
        """A user with these roles and what they allow."""
        return User(name, tuple(roles), source, self.settings.permissions(roles), self.settings.clusters(roles))

    def ready(self) -> bool:
        """The signing key is known: sessions can be opened."""
        return bool(self._key())

    def _local(self, name: str) -> LocalUser | None:
        if name == ADMIN and self.settings.admin:
            return LocalUser(ADMIN, "admin")
        return next((u for u in self.settings.users if u.name == name), None)

    def _password(self, user: LocalUser) -> str:
        if user.name == ADMIN and self.settings.admin:
            return self._secret(PASSWORD_KEY)
        if user.password_file:
            try:
                return Path(user.password_file).read_text().strip()
            except OSError as exc:
                log.warning("password of user %r not readable from %s: %s", user.name, user.password_file, exc)
                return ""
        return os.environ.get(user.password_env, "") if user.password_env else ""

    def _fingerprint(self, password: str) -> str:
        """Ties a session to the password it was opened with: a new password closes the sessions."""
        return hmac.new(self._key(), b"password:" + password.encode(), hashlib.sha256).hexdigest()[:16]

    def check_password(self, name: str, password: str) -> User | None:
        user = self._local(name)
        expected = self._password(user) if user else ""
        # compare_digest on every attempt: the time taken does not tell whether the account exists
        valid = hmac.compare_digest(password.encode(), (expected or secrets.token_hex(16)).encode())
        return self.user(user.name, [user.role]) if user and expected and valid else None

    def sign(self, payload: dict) -> str:
        """`payload` as a cookie value signed with the session key."""
        body = _b64(json.dumps(payload, separators=(",", ":")).encode())
        return f"{body}.{_b64(hmac.new(self._key(), body.encode(), hashlib.sha256).digest())}"

    def unsign(self, value: str, now: float | None = None) -> dict | None:
        """The payload of a value made by sign(), None when it is forged or expired (its `e`)."""
        key = self._key()
        body, _, signature = value.partition(".")
        if not key or not signature:
            return None
        expected = _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature.encode(), expected.encode()):
            return None
        try:
            payload = json.loads(_unb64(body))
        except (ValueError, binascii.Error):
            return None
        if not isinstance(payload, dict) or payload.get("e", 0) < (now or time.time()):
            return None
        return payload

    def session(self, user: User, now: float | None = None) -> str:
        """The cookie value of a new session."""
        payload = {"u": user.name, "e": int((now or time.time()) + self.settings.session_duration)}
        if user.source == "oidc":  # the roles from the groups at login: a change applies at the next login
            payload |= {"s": "oidc", "r": list(user.roles)}
        else:
            local = self._local(user.name)
            payload["f"] = self._fingerprint(self._password(local)) if local else ""
        return self.sign(payload)

    def from_session(self, value: str, now: float | None = None) -> User | None:
        """The user of a session cookie, None when it is forged, expired, or its password changed."""
        payload = self.unsign(value, now)
        if payload is None:
            return None
        if payload.get("s") == "oidc":
            roles = payload.get("r")
            roles = [roles] if isinstance(roles, str) else roles if isinstance(roles, list) else []  # str: 1.1 sessions
            # A role removed from the settings since the login is dropped; none left: the user logs in again.
            roles = [r for r in roles if r in self.settings.role_names]
            return self.user(payload.get("u", ""), roles, "oidc") if self.settings.oidc.issuer and roles else None
        local = self._local(payload.get("u", ""))
        if local is None:
            return None
        password = self._password(local)
        if not password or not hmac.compare_digest(payload.get("f", ""), self._fingerprint(password)):
            return None
        return self.user(local.name, [local.role])  # the role of now: a change applies to the open sessions

    def from_basic(self, header: str) -> User | None:
        """The user of an `Authorization: Basic` header (scripts calling the API)."""
        credentials = self._basic(header)
        return self.check_password(*credentials) if credentials else None

    @staticmethod
    def _basic(header: str) -> tuple[str, str] | None:
        """(name, password) of an `Authorization: Basic` header."""
        scheme, _, credentials = header.partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            name, _, password = base64.b64decode(credentials).decode().partition(":")
        except (ValueError, binascii.Error):
            return None
        return name, password

    def basic_name(self, header: str) -> str:
        """The account an `Authorization: Basic` header names, for the logs."""
        return (self._basic(header) or ("",))[0]

    @staticmethod
    def _api_key_raw(key: ApiKey) -> str:
        if key.key_file:
            try:
                return Path(key.key_file).read_text().strip()
            except OSError as exc:
                log.warning("API key %r not readable from %s: %s", key.name, key.key_file, exc)
                return ""
        return os.environ.get(key.key_env, "").strip() if key.key_env else ""

    def _api_key_value(self, key: ApiKey) -> str:
        """The key, empty when it is not set or not in the format of the API keys (then it never matches)."""
        value = self._api_key_raw(key)
        if value and not API_KEY_FORMAT.fullmatch(value):
            if key.name not in self._bad_format:  # once per key, not at each request
                self._bad_format.add(key.name)
                log.warning("API key %r refused: its value is not in the expected format, %s", key.name, API_KEY_FORMAT_TEXT)
            return ""
        self._bad_format.discard(key.name)
        return value

    def api_key_state(self, key: ApiKey, now: float | None = None) -> str:
        """ok, expired, missing (no value where it is read from) or format (a value in the wrong format)."""
        if not self._api_key_raw(key):
            return "missing"
        if not self._api_key_value(key):
            return "format"
        expires = key.expires_at()
        return "expired" if expires and expires.timestamp() <= (now or time.time()) else "ok"

    def from_api_key(self, value: str, now: float | None = None) -> tuple[User | None, str]:
        """The user of an API key (`X-API-Key` or `Authorization: Bearer`), or None and why it is refused."""
        now = now or time.time()
        if not API_KEY_FORMAT.fullmatch(value):
            return None, f"invalid API key: expected {API_KEY_FORMAT_TEXT.split(' (')[0]}"
        matching = []
        for key in self.settings.api_keys:
            expected = self._api_key_value(key)
            # compare_digest with every key: the time taken does not tell which one is close
            if hmac.compare_digest(value.encode(), (expected or secrets.token_hex(16)).encode()) and expected:
                matching.append(key)
        if not matching:
            return None, "invalid API key"
        # The same value under several names (a key renewed under a new name): a valid one wins
        for key in matching:
            expires = key.expires_at()
            if not expires or expires.timestamp() > now:
                return self.user(key.name, [key.role], "apikey"), ""
        return None, f"API key {matching[0].name!r} expired (expires: {matching[0].expires})"

    @property
    def local_accounts(self) -> bool:
        """Some account logs in with a password (else the login page only offers the SSO)."""
        return self.settings.admin or bool(self.settings.users)

    @property
    def anonymous(self) -> User | None:
        role = self.settings.anonymous_role
        return self.user("anonymous", [role], "anonymous") if role else None


AUTH_SECRET_RETRY = 30  # seconds


async def keep_auth_secret(core: client.CoreV1Api | None, namespace: str, auth: Authenticator) -> None:
    """At startup: create the auth Secret when it is missing (admin password, session key), retried until it
    works, then hand its values to the Authenticator until the kubelet mounts it."""
    import asyncio

    name = auth.settings.secret_name
    if core is None:
        log.warning(
            "auth.enabled: no Kubernetes API of the cluster kube-power runs in, the auth Secret is not created: "
            "mount one in %s (keys admin.password and session.key)",
            auth.settings.secret_dir,
        )
        return
    while True:
        try:
            auth.fallback = await asyncio.to_thread(ensure_secret, core, namespace, name)
            return
        except client.ApiException as exc:
            log.error(
                "cannot read or create the auth Secret %s/%s: %s %s - the ServiceAccount needs get and create on "
                "this Secret (Helm chart: rbac.create=true), retry in %ss",
                namespace,
                name,
                exc.status,
                exc.reason,
                AUTH_SECRET_RETRY,
            )
            await asyncio.sleep(AUTH_SECRET_RETRY)
