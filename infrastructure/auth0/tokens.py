import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import jwt
import requests
from jwt import PyJWKClient

from infrastructure.config import Settings, get_settings

log = logging.getLogger(__name__)


class Auth0Error(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    sub: str
    email: str
    email_verified: bool
    raw: dict[str, Any]
    # from the access token's `permissions` claim: Auth0 RBAC, see api/permissions.py
    permissions: frozenset[str] = frozenset()
    username: str = ""
    # the username the member chose at Auth0 sign-up: the namespaced `username` claim a
    # Login Action adds. Used once, when their account is first provisioned.
    requested_username: str = ""

    def can(self, permission: str) -> bool:
        return permission in self.permissions


def _permissions(payload: dict[str, Any]) -> frozenset[str]:
    perms = payload.get("permissions")
    if not isinstance(perms, list):
        return frozenset()
    return frozenset(p for p in perms if isinstance(p, str))


class _JWKSCache:
    def __init__(self, jwks_uri: str, ttl: int = 86_400):
        self._uri = jwks_uri
        self._ttl = ttl
        self._client: PyJWKClient | None = None
        self._loaded_at = 0.0
        self._lock = threading.Lock()

    def client(self) -> PyJWKClient:
        now = time.time()
        if self._client is None or now - self._loaded_at > self._ttl:
            with self._lock:
                if self._client is None or time.time() - self._loaded_at > self._ttl:
                    # Our own User-Agent: Cloudflare, in front of the Auth0 custom domain, answers
                    # urllib's default (Python-urllib/x.y) with 403, and then no token verifies.
                    self._client = PyJWKClient(
                        self._uri,
                        cache_keys=True,
                        headers={"User-Agent": "drexapi/1.0"},
                    )
                    self._loaded_at = time.time()
        return self._client


_jwks: _JWKSCache | None = None
_jwks_lock = threading.Lock()


def _jwks_cache(settings: Settings) -> _JWKSCache:
    global _jwks
    if _jwks is None:
        with _jwks_lock:
            if _jwks is None:
                if not settings.auth0_domain:
                    raise Auth0Error("AUTH0_DOMAIN not configured")
                _jwks = _JWKSCache(
                    f"https://{settings.auth0_domain}/.well-known/jwks.json"
                )
    return _jwks


def _userinfo(token: str, settings: Settings) -> dict[str, Any]:
    if not settings.auth0_domain:
        raise Auth0Error("AUTH0_DOMAIN not configured")
    try:
        resp = requests.get(
            f"https://{settings.auth0_domain}/userinfo",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
    except requests.RequestException as exc:
        log.warning("auth0 /userinfo unreachable: %s", exc)
        raise Auth0Error("Could not verify token") from exc
    if resp.status_code != 200:
        raise Auth0Error(f"userinfo failed: {resp.status_code}")
    return resp.json()


def _claims_from_userinfo(token: str, settings: Settings) -> Principal:
    info = _userinfo(token, settings)
    sub = info.get("sub")
    if not sub:
        raise Auth0Error("userinfo missing sub")
    ns = settings.auth0_claims_namespace
    return Principal(
        sub=sub,
        email=info.get("email") or info.get(f"{ns}email", ""),
        email_verified=bool(
            info.get("email_verified") or info.get(f"{ns}email_verified")
        ),
        raw=info,
        requested_username=str(info.get(f"{ns}username") or ""),
    )


_email_cache: dict[str, tuple[float, str, bool]] = {}
_email_cache_lock = threading.Lock()
_EMAIL_CACHE_MAX = 10_000


def _cached_userinfo_email(
    token: str, payload: dict[str, Any], settings: Settings
) -> tuple[str, bool]:
    key = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    hit = _email_cache.get(key)
    if hit and hit[0] > now:
        return hit[1], hit[2]
    info = _userinfo(token, settings)
    ns = settings.auth0_claims_namespace
    email = info.get("email") or info.get(f"{ns}email", "")
    verified = bool(info.get("email_verified") or info.get(f"{ns}email_verified"))
    with _email_cache_lock:
        if len(_email_cache) >= _EMAIL_CACHE_MAX:
            for k in [k for k, v in _email_cache.items() if v[0] <= now]:
                del _email_cache[k]
            if len(_email_cache) >= _EMAIL_CACHE_MAX:
                _email_cache.clear()
        # until the token expires
        _email_cache[key] = (float(payload.get("exp", now)), email, verified)
    return email, verified


def verify_token(token: str, settings: Settings) -> Principal:
    if not token:
        raise Auth0Error("Empty token")

    # JWE access tokens (5 parts) are what Auth0 issues when the client asks for no
    # audience. /userinfo accepts any of them for the tenant, so they carry no proof
    # the token was meant for this API: refuse them unless explicitly allowed.
    if token.count(".") == 4:
        if not settings.auth0_allow_userinfo_tokens:
            raise Auth0Error(
                "Token was not issued for this API; request it with the API audience"
            )
        return _claims_from_userinfo(token, settings)

    try:
        signing_key = _jwks_cache(settings).client().get_signing_key_from_jwt(token).key
    except Auth0Error:
        raise
    except TimeoutError as exc:
        log.warning("JWKS signing key lookup timed out")
        raise Auth0Error("Could not verify token") from exc
    except Exception as exc:
        log.warning("JWKS signing key lookup failed: %s", exc)
        raise Auth0Error("Invalid token") from exc

    try:
        payload = jwt.decode(
            token,
            signing_key,
            algorithms=["RS256"],
            audience=settings.auth0_audience,
            issuer=f"https://{settings.auth0_domain}/",
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise Auth0Error("Token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise Auth0Error(f"Invalid token: {exc}") from exc

    sub = payload.get("sub")
    if not sub:
        raise Auth0Error("Token missing sub")
    ns = settings.auth0_claims_namespace
    email = payload.get("email") or payload.get(f"{ns}email", "")
    email_verified = bool(
        payload.get("email_verified") or payload.get(f"{ns}email_verified")
    )

    # Auth0 puts no email in access tokens unless a Login Action adds the
    # namespaced claim. Provisioning requires one, so fall back to /userinfo,
    # once per token: Auth0 rate-limits /userinfo per user, and an app makes
    # many requests with the same token.
    if not email:
        email, email_verified = _cached_userinfo_email(token, payload, settings)

    return Principal(
        sub=sub,
        email=email,
        email_verified=email_verified,
        raw=payload,
        permissions=_permissions(payload),
        requested_username=str(payload.get(f"{ns}username") or ""),
    )
