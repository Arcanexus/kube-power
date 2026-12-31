"""Adapted from kube-tower's web/login.py.

Login page, sessions and roles on every request (auth.enabled).

Without a session a page leads to the login page, the API answers 401. Each request that changes something
(POST: stop and start an app) needs a permission of the user's roles: without it the answer is 403. Which
clusters a user sees is checked by the API itself (User.sees). The requests of the users that change
something, and the refusals, are logged with their name.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from contextvars import ContextVar
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from kube_power.auth import COOKIE, Authenticator, User
from kube_power.config import PERMISSIONS
from kube_power.oidc import OidcClient, OidcError, OidcUnreachable, pkce
from kube_power.web.i18n import t
from kube_power.web.security import LOGIN_BODY, read_body

if TYPE_CHECKING:
    from kube_power.web.oauth import TokenChecker

log = logging.getLogger(__name__)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Reached without a session: probes, static files, the login page itself.
OPEN_PATHS = ("/healthz", "/readyz", "/login", "/auth/", "/api/dex/", "/static/", "/.well-known/")
MCP_PATH = "/mcp"  # opened by an API key or an OAuth token: neither a session, Basic auth nor the anonymous role
OIDC_COOKIE = "kube_power_oidc"  # state of a login with the provider, while the user is there
OIDC_LOGIN_TIME = 600  # seconds to log in with the provider
FAILED_LOGIN_DELAY = 1.0  # seconds: slows down password guessing, with auth.Throttle
TOO_MANY = "too many failed logins from this address: wait 5 minutes"
# Who sends the request being served, for the templates: (login on, user).
current: ContextVar[tuple[bool, User | None]] = ContextVar("kube_power_user", default=(False, None))


# Requests that change something, and the permission each one needs. Any other one needs every permission (admin).
ACTION_PATHS = [
    (re.compile(r"/api/clusters/[^/]+/apps/[^/]+/(stop|start)"), ("power",)),
    (re.compile(r"/api/notifications/test"), ("settings",)),
]


def is_mcp(path: str) -> bool:
    return path.rstrip("/") == MCP_PATH


def required_permissions(method: str, path: str, query) -> tuple[str, ...]:
    """What a request needs besides a login: nothing for the pages and reads, `power` to stop and start an app,
    `settings` for the Administration page and to test the notifications, `logs` for its Logs tab and the API of the
    logs, every permission (admin) for any other change."""
    if is_mcp(path):  # reading takes a POST too: each tool checks what it needs
        return ()
    if method not in SAFE_METHODS:
        if path in ("/logout", "/login"):
            return ()
        return next((needed for pattern, needed in ACTION_PATHS if pattern.fullmatch(path)), PERMISSIONS)
    if path.startswith("/api/logs"):
        return ("logs",)
    if path.rstrip("/") == "/administration":
        return ("logs",) if query.get("tab") == "logs" else ("settings",)
    return ()


def can(permission: str) -> bool:
    """The user of the request may do this (config.PERMISSIONS): always when the login is off."""
    enabled, user = current.get()
    return not enabled or (user is not None and user.can(permission))


def current_permissions() -> frozenset[str]:
    """What the user of the request may do: everything when the login is off."""
    enabled, user = current.get()
    return frozenset(PERMISSIONS) if not enabled else user.permissions if user else frozenset()


def can_act() -> bool:
    """The request may change everything: login off, or every permission (admin)."""
    enabled, user = current.get()
    return not enabled or (user is not None and user.admin)


def current_user() -> User | None:
    return current.get()[1]


def visible_clusters() -> tuple[str, ...] | None:
    """Patterns of the clusters the user of the request sees, None for all of them (or the login off)."""
    enabled, user = current.get()
    return user.clusters if enabled and user is not None else None


def sees(cluster: str) -> bool:
    """The user of the request sees this cluster: always when the login is off."""
    enabled, user = current.get()
    return not enabled or (user is not None and user.sees(cluster))


# The page to go back to after the login: relative, without scheme nor host (no redirection to another site).
_NEXT = re.compile(r"(?!/)(?!.*//)(?!.*\.\.)[\w\-./]*(\?[\w\-.~%=&+]*)?")


def safe_next(value: str) -> str:
    return value if _NEXT.fullmatch(value or "") else ""


def _to_root(request: Request) -> str:
    """Relative path from the requested URL to the root of the UI, whatever the sub-path it is exposed under."""
    return "../" * (request.url.path.count("/") - 1) or ""


def _client(request: Request) -> str:
    """Its address; behind a trusted proxy, uvicorn already took it from X-Forwarded-For."""
    return request.client.host if request.client else "?"


async def basic_user(request: Request, auth: Authenticator) -> tuple[User | None, bool]:
    """The user of the Basic auth of a request, and whether its address failed too many times (then nothing is checked).
    A wrong password is slowed down and logged, as on the login page."""
    header, address = request.headers.get("authorization", ""), _client(request)
    if not header.lower().startswith("basic "):
        return None, False
    if auth.throttle.blocked(address):
        return None, True
    if (user := auth.from_basic(header)) is None:
        await failed_login(auth, auth.basic_name(header), address)
    return user, False


async def failed_login(auth: Authenticator, name: str, address: str) -> None:
    auth.throttle.failed(address)
    log.warning("failed login for %r from %s", name, address)
    await asyncio.sleep(FAILED_LOGIN_DELAY)


async def mcp_user(key: str, auth: Authenticator, tokens: TokenChecker | None) -> tuple[User | None, Response | None]:
    """The caller of /mcp from an API key or an OAuth token (`tokens`: OAuth is on), or the answer that refuses it."""
    if key.startswith("kp_") or (key and tokens is None):
        user, refused = auth.from_api_key(key)
        return user, None if user else JSONResponse({"detail": refused}, 401)
    if tokens is None:
        return None, JSONResponse({"detail": "API key required: X-API-Key or Authorization: Bearer"}, 401)
    if not key:
        detail = "login required: OAuth, or an API key (X-API-Key or Authorization: Bearer)"
        return None, JSONResponse({"detail": detail}, 401, {"WWW-Authenticate": tokens.challenge()})
    try:
        user = await tokens.user(key)
    except OidcUnreachable as exc:
        return None, JSONResponse({"detail": str(exc)}, 503)
    except OidcError as exc:
        return None, JSONResponse({"detail": str(exc)}, 401, {"WWW-Authenticate": tokens.challenge("invalid_token")})
    if not user.roles:  # a new login would not change it: no 401
        return None, JSONResponse({"detail": f"{user.name} is in none of the groups allowed in kube-power"}, 403)
    return user, None


def add_login(app: FastAPI, auth: Authenticator, oidc: OidcClient | None = None, tokens: TokenChecker | None = None) -> None:
    from kube_power.web.templating import templates  # the layout and its assets

    settings = auth.settings
    app.state.auth = auth
    if oidc is None and settings.oidc.issuer:
        oidc = OidcClient(settings)

    def api_key_of(request: Request) -> str:
        """The API key sent with the request: `X-API-Key: <key>` or `Authorization: Bearer <key>`."""
        if key := request.headers.get("x-api-key", "").strip():
            return key
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        return value.strip() if scheme.lower() == "bearer" else ""

    def session_of(request: Request) -> User | None:
        return auth.from_session(cookie) if (cookie := request.cookies.get(COOKIE)) else None

    def unauthenticated(request: Request) -> Response:
        path = request.url.path
        if path.startswith("/api/") or path == "/metrics":
            # no Basic challenge for the page's own requests (fetch): the browser would show its own dialog
            fetch = request.headers.get("sec-fetch-mode") in ("cors", "same-origin")
            headers = {} if fetch else {"WWW-Authenticate": 'Basic realm="kube-power"'}
            detail = "login required: a session, an API key (X-API-Key or Authorization: Bearer) or Basic auth of a local user"
            return JSONResponse({"detail": detail}, 401, headers)
        target = path.lstrip("/") + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"{_to_root(request)}login" + (f"?next={quote(target)}" if target else ""), 303)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        path = request.url.path
        opened = path.startswith(OPEN_PATHS) or (path == "/metrics" and settings.metrics_public)
        refused = ""
        if is_mcp(path):
            user, answer = await mcp_user(api_key_of(request), auth, tokens)
            if answer is not None:
                reason = json.loads(answer.body)["detail"]
                log.warning("%s %s from %s refused: %s", request.method, path, _client(request), reason)
                return answer
        elif key := api_key_of(request):  # a key given: no fallback to a session or the anonymous role
            user, refused = auth.from_api_key(key)
        elif (user := session_of(request)) is None:
            blocked = False
            if not opened:  # the Basic auth sent to Dex is the one of its own clients
                user, blocked = await basic_user(request, auth)
            if blocked:
                return JSONResponse({"detail": TOO_MANY}, status_code=429)
            user = user or auth.anonymous
        current.set((True, user))
        if opened:
            return await call_next(request)
        if refused:
            log.warning("%s %s from %s refused: %s", request.method, path, _client(request), refused)
            return JSONResponse({"detail": refused}, status_code=401)
        if user is None:
            return unauthenticated(request)
        needed = required_permissions(request.method, path, request.query_params)
        if missing := [p for p in needed if not user.can(p)]:
            log.warning(
                "%s (%s) not allowed to %s %s: permission %s needed",
                user.name,
                user.role,
                request.method,
                path,
                ", ".join(missing),
            )
            return JSONResponse({"detail": f"permission {', '.join(missing)} needed"}, status_code=403)
        if request.method not in SAFE_METHODS and path != "/logout":
            # a stop or a start has its own line (actions.py), with the app
            level = logging.DEBUG if ACTION_PATHS[0][0].fullmatch(path) or is_mcp(path) else logging.INFO
            log.log(level, "%s (%s): %s %s", user.name, user.role, request.method, path, extra={"user": user.name})
        return await call_next(request)

    def login_page(request: Request, error: str = "", status: int = 200, name: str = "") -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "error": error,
                "name": name,
                "next": safe_next(request.query_params.get("next", "")),
                "ready": auth.ready(),
                "local_accounts": auth.local_accounts,
                "sso": settings.oidc.name if oidc else "",
            },
            status_code=status,
        )

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    async def login_form(request: Request):
        return login_page(request)

    @app.post("/login", include_in_schema=False)
    async def login(request: Request):
        body = await read_body(request, LOGIN_BODY)
        form = {k: v[0] for k, v in parse_qs(body.decode(errors="replace")).items()}
        name, password = form.get("username", "").strip(), form.get("password", "")
        if not auth.ready():
            return login_page(request, t("login.not_ready"), 503, name)
        if auth.throttle.blocked(_client(request)):
            return login_page(request, t("login.blocked"), 429, name)
        user = auth.check_password(name, password)
        if user is None:
            await failed_login(auth, name, _client(request))
            return login_page(request, t("login.wrong"), 401, name)
        log.info("%s (%s) logged in from %s", user.name, user.role, _client(request), extra={"user": user.name})
        return logged_in(request, user, f"./{safe_next(form.get('next', ''))}")

    def logged_in(request: Request, user: User, target: str) -> Response:
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(
            COOKIE,
            auth.session(user),
            max_age=settings.session_duration,
            path="/",
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
        return response

    @app.get("/auth/login", include_in_schema=False)
    async def sso_login(request: Request):
        """To the provider, with the state of this login in a signed cookie (state, nonce, PKCE verifier)."""
        if oidc is None:
            return Response(status_code=404)
        if not auth.ready():
            return login_page(request, t("login.not_ready"), 503)
        state, nonce, (verifier, challenge) = secrets.token_urlsafe(24), secrets.token_urlsafe(24), pkce()
        try:
            url = await oidc.authorization_url(state, nonce, challenge)
        except OidcError as exc:
            log.warning("SSO login not started: %s", exc)
            return login_page(request, t("login.sso_down", error=exc), 502)
        payload = {"st": state, "n": nonce, "v": verifier, "x": safe_next(request.query_params.get("next", ""))}
        response = RedirectResponse(url, status_code=303)
        response.set_cookie(
            OIDC_COOKIE,
            auth.sign(payload | {"e": int(time.time() + OIDC_LOGIN_TIME)}),
            max_age=OIDC_LOGIN_TIME,
            path="/",
            httponly=True,
            samesite="lax",  # sent when the provider sends the user back (a top-level GET)
            secure=request.url.scheme == "https",
        )
        return response

    @app.get("/auth/callback", include_in_schema=False)
    async def sso_callback(request: Request):
        if oidc is None:
            return Response(status_code=404)
        params = request.query_params
        flow = auth.unsign(request.cookies.get(OIDC_COOKIE, ""))
        try:
            if error := params.get("error"):
                raise OidcError(f"the provider refused the login: {error} {params.get('error_description', '')}".strip())
            if flow is None or not secrets.compare_digest(params.get("state", ""), str(flow.get("st", ""))):
                raise OidcError("this login was not started here or took more than 10 minutes: log in again")
            user = await oidc.user(params.get("code", ""), flow["v"], flow["n"])
        except OidcError as exc:
            log.warning("SSO login failed from %s: %s", _client(request), exc)
            response = login_page(request, t("login.sso_failed", error=exc), 401)
        else:
            log.info(
                "%s (%s) logged in with %s from %s",
                user.name, user.role, settings.oidc.name, _client(request), extra={"user": user.name},
            )  # fmt: skip
            response = logged_in(request, user, f"../{flow.get('x', '')}")  # from auth/callback to the root
        response.delete_cookie(OIDC_COOKIE, path="/")
        return response

    @app.post("/logout", include_in_schema=False)
    async def logout(request: Request):
        if user := current_user():
            log.info("%s logged out", user.name, extra={"user": user.name})
        response = RedirectResponse("login", status_code=303)
        response.delete_cookie(COOKIE, path="/")
        return response
