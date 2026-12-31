"""OAuth 2 on /mcp: kube-power is the resource server, the provider of the login makes the tokens.

A token comes from outside, unlike the ID token of the login (oidc.py): its signature is checked with the published keys of
the provider. Imported only when mcp.oauth.enabled is true: PyJWT comes with the MCP SDK.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import time

import httpx
import jwt
from fastapi import FastAPI

from kube_power.auth import User
from kube_power.config import AuthSettings, McpOauthSettings
from kube_power.oidc import CLOCK_SKEW, OidcClient, OidcError, OidcUnreachable

log = logging.getLogger(__name__)

METADATA_PATH = "/.well-known/oauth-protected-resource"
# Never a symmetric one: the public key of the provider would then be the secret that signs a forged token
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]
KEYS_TTL, KEYS_RETRY = 3600, 60  # seconds: the keys are read again after the first, or the second for an unknown one
FAILED_RETRY = 10  # seconds before the provider is asked again after a failure
KEPT = 1000  # tokens whose groups were asked to the provider


class TokenChecker:
    """Who an access token stands for."""

    def __init__(self, auth: AuthSettings, oauth: McpOauthSettings):
        self.auth, self.oauth = auth, oauth
        same = oauth.issuer.rstrip("/") == auth.oidc.issuer.rstrip("/")
        provider = auth.oidc.provider_url if same else ""
        oidc = dataclasses.replace(auth.oidc, issuer=oauth.issuer, client_id=oauth.client_id, provider_url=provider)
        self.oidc = OidcClient(dataclasses.replace(auth, oidc=oidc), setting="mcp.oauth.issuer")
        self.resource = auth.url.rstrip("/") + "/mcp"
        self._keys: dict[str, jwt.PyJWK] = {}
        self._keys_at: float | None = None
        self._provider: dict = {}  # its metadata, read with the keys
        self._failed_at: float | None = None
        self._failure = ""
        self._reading = asyncio.Lock()
        self._groups: dict[str, tuple[float, object]] = {}  # by hash of the token: (its expiry, the groups)

    def metadata(self) -> dict:
        """RFC 9728: where a client of /mcp gets its token."""
        return {
            "resource": self.resource,
            "authorization_servers": [self.oauth.issuer],
            "scopes_supported": self.auth.oidc.scopes,
            "bearer_methods_supported": ["header"],
            "resource_name": "kube-power",
        }

    def challenge(self, error: str = "") -> str:
        """The WWW-Authenticate header of a 401, which starts the login in the client."""
        where = f"{self.auth.url.rstrip('/')}{METADATA_PATH}/mcp"
        parts = [f'error="{error}"'] if error else []
        parts += [f'resource_metadata="{where}"', f'scope="{" ".join(self.auth.oidc.scopes)}"']
        return "Bearer " + ", ".join(parts)

    async def _get(self, url: str, what: str, **kwargs) -> dict:
        try:
            async with self.oidc._client() as client:
                resp = await client.get(url, **kwargs)
            found = resp.json() if resp.status_code == 200 else None
        except (httpx.HTTPError, ValueError) as exc:
            raise OidcUnreachable(f"cannot read {what} of the provider: {exc!r}") from exc
        if resp.status_code in (401, 403):
            raise OidcError(f"invalid token: the provider refuses it (HTTP {resp.status_code})")
        if not isinstance(found, dict):
            raise OidcUnreachable(f"cannot read {what} of the provider: HTTP {resp.status_code}")
        return found

    async def _read_keys(self) -> None:
        provider = await self.oidc.metadata()
        published = await self._get(provider.get("jwks_uri", ""), "the keys")
        keys = {}
        for data in published.get("keys") or []:
            try:
                keys[data.get("kid", "")] = jwt.PyJWK(data)
            except (jwt.PyJWTError, AttributeError) as exc:  # a key of a kind it does not know: the others are fine
                log.debug("key of the provider not used: %r", exc)
        self._provider, self._keys, self._keys_at = provider, keys, time.monotonic()

    async def _key(self, kid: str) -> jwt.PyJWK:
        """The published key a token names. Anyone may send a token, so the provider is asked by one request at a time, and
        not again too soon, whether for an unknown key or after a failure. While it is down, the known keys are kept."""
        async with self._reading:
            now = time.monotonic()
            age = None if self._keys_at is None else now - self._keys_at
            due = age is None or age > KEYS_TTL or (kid not in self._keys and age > KEYS_RETRY)
            if due and (self._failed_at is None or now - self._failed_at > FAILED_RETRY):
                try:
                    await self._read_keys()
                    self._failed_at = None
                except OidcUnreachable as exc:
                    self._failed_at, self._failure = time.monotonic(), str(exc)
                    log.warning("the OAuth tokens of the MCP server cannot be checked: %s", exc)
        if kid in self._keys:
            return self._keys[kid]
        if self._failed_at is not None:
            raise OidcUnreachable(self._failure)
        raise OidcError("invalid token: signed with an unknown key")

    async def _claims(self, token: str) -> dict:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALGORITHMS:
                raise OidcError("invalid token: its signature is not of an accepted kind")
            key = await self._key(header.get("kid", ""))
            return jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=self.oauth.client_id,
                issuer=self._provider["issuer"],
                leeway=CLOCK_SKEW,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise OidcError(f"invalid token: {exc}") from None

    async def _groups_of(self, token: str, claims: dict) -> list[str]:
        """The groups of the token, else of the userinfo endpoint, asked once per token."""
        name, now = self.auth.oidc.groups_claim, time.time()
        groups = claims.get(name)
        if groups is None and (url := self._provider.get("userinfo_endpoint")):
            digest = hashlib.sha256(token.encode()).hexdigest()
            if digest not in self._groups:
                info = await self._get(url, "the groups", headers={"Authorization": f"Bearer {token}"})
                self._groups = {k: v for k, v in self._groups.items() if v[0] > now}
                while len(self._groups) >= KEPT:
                    del self._groups[next(iter(self._groups))]
                self._groups[digest] = (claims["exp"] + CLOCK_SKEW, info.get(name) if info.get("sub") == claims["sub"] else None)
            groups = self._groups[digest][1]
        if isinstance(groups, str):
            return [groups]
        return [str(g) for g in groups] if isinstance(groups, list) else []

    async def user(self, token: str) -> User:
        """The user of a token, without a role when none of their groups gives one. Raises OidcError for a bad token,
        OidcUnreachable when the provider cannot tell."""
        claims = await self._claims(token)
        name = str(claims.get(self.auth.oidc.username_claim) or claims.get("email") or claims["sub"])
        roles = self.oidc.roles(await self._groups_of(token, claims))
        allowed = self.auth.permissions(roles) & ({"power"} if self.oauth.power else set())
        return User(f"{name} (MCP)", tuple(roles), "oauth", frozenset(allowed), self.auth.clusters(roles))


def add_metadata(app: FastAPI, tokens: TokenChecker) -> None:
    @app.get(METADATA_PATH + "/mcp", include_in_schema=False)
    @app.get(METADATA_PATH, include_in_schema=False)
    async def protected_resource() -> dict:
        return tokens.metadata()
