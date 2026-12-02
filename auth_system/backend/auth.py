"""
auth.py — Stateless JWT verification and RBAC for FastAPI.

Design:
  - Fetches Keycloak's JWKS once and caches the public keys with a TTL
    (default 10 minutes). The cache is refreshed automatically on expiry
    or on a 401-triggering key-rotation event.
  - Validates RS256 tokens fully: signature, issuer, audience, expiry.
  - Exposes two reusable FastAPI dependencies:
      get_current_user  → returns a typed User model
      require_role(...)  → enforces RBAC; raises 403 on mismatch
"""

import os
import logging
import time
from typing import Any

import httpx
import jwt
from jwt import PyJWKClient, PyJWKClientError, InvalidTokenError
from cachetools import TTLCache
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration (from environment)
# ---------------------------------------------------------------------------

KEYCLOAK_URL: str = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
KEYCLOAK_REALM: str = os.getenv("KEYCLOAK_REALM", "app-realm")
KEYCLOAK_AUDIENCE: str = os.getenv("KEYCLOAK_AUDIENCE", "fastapi-api")

ISSUER: str = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}"
JWKS_URL: str = f"{ISSUER}/protocol/openid-connect/certs"

# ---------------------------------------------------------------------------
# JWKS cache — one entry keyed by JWKS_URL, TTL = 600 s (10 min)
# ---------------------------------------------------------------------------

_jwks_cache: TTLCache = TTLCache(maxsize=4, ttl=600)


def _get_jwks_client() -> PyJWKClient:
    """
    Return a PyJWKClient backed by an in-memory TTL cache.

    PyJWKClient already handles fetching and caching individual JWKs
    internally, but we wrap it in our own TTLCache so the client object
    (and its key set) is replaced after the TTL expires, forcing a fresh
    JWKS fetch and picking up rotated keys automatically.
    """
    if JWKS_URL not in _jwks_cache:
        logger.info("JWKS cache miss — fetching from %s", JWKS_URL)
        _jwks_cache[JWKS_URL] = PyJWKClient(
            JWKS_URL,
            cache_jwk_set=True,
            lifespan=600,          # PyJWKClient internal cache lifetime (s)
        )
    return _jwks_cache[JWKS_URL]


def _invalidate_jwks_cache() -> None:
    """Force a fresh JWKS fetch on the next request (key rotation)."""
    _jwks_cache.pop(JWKS_URL, None)
    logger.info("JWKS cache invalidated")


# ---------------------------------------------------------------------------
# User model
# ---------------------------------------------------------------------------

class User(BaseModel):
    user_id: str          # `sub` claim
    username: str         # `preferred_username`
    email: str            # `email`
    roles: list[str]      # realm roles from `realm_access.roles`
    raw_claims: dict[str, Any]  # full decoded payload for downstream use


# ---------------------------------------------------------------------------
# Token decoding
# ---------------------------------------------------------------------------

def _decode_token(token: str) -> dict[str, Any]:
    """
    Validate and decode a Keycloak-issued JWT.

    Verifications performed:
      - RS256 signature against JWKS public key
      - `exp` (expiry)
      - `iss` (issuer = Keycloak realm URL)
      - `aud` (audience must contain KEYCLOAK_AUDIENCE)

    Raises HTTP 401 on any validation failure.
    """
    jwks_client = _get_jwks_client()

    try:
        signing_key = jwks_client.get_signing_key_from_jwt(token)
    except PyJWKClientError as exc:
        # May be a rotated key — invalidate cache and retry once
        logger.warning("JWKS key lookup failed (%s), retrying after cache clear", exc)
        _invalidate_jwks_cache()
        try:
            signing_key = _get_jwks_client().get_signing_key_from_jwt(token)
        except PyJWKClientError as exc2:
            logger.error("JWKS key lookup failed after retry: %s", exc2)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unable to fetch token signing keys.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=KEYCLOAK_AUDIENCE,
            issuer=ISSUER,
            options={
                "verify_exp": True,
                "verify_iss": True,
                "verify_aud": True,
            },
        )
        return payload

    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidAudienceError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token audience does not include '{KEYCLOAK_AUDIENCE}'.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidIssuerError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token issuer is invalid. Expected: {ISSUER}",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except InvalidTokenError as exc:
        logger.warning("JWT validation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or malformed token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------

_bearer_scheme = HTTPBearer(
    scheme_name="Keycloak JWT",
    description="Paste the Bearer access token obtained from Keycloak.",
    auto_error=True,
)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer_scheme),
) -> User:
    """
    FastAPI dependency — validates the Bearer token and returns a User.

    Inject with:
        current_user: User = Depends(get_current_user)
    """
    payload = _decode_token(credentials.credentials)

    realm_access: dict = payload.get("realm_access", {})
    roles: list[str] = realm_access.get("roles", [])

    return User(
        user_id=payload.get("sub", ""),
        username=payload.get("preferred_username", ""),
        email=payload.get("email", ""),
        roles=roles,
        raw_claims=payload,
    )


def require_role(required_roles: list[str]):
    """
    FastAPI dependency factory — enforces RBAC.

    Raises HTTP 403 if the authenticated user has none of the required roles.

    Usage:
        @router.post("/reports/generate")
        async def generate_report(
            user: User = Depends(require_role(["ANALYST", "ADMIN"]))
        ):
            ...
    """
    async def _enforce(user: User = Depends(get_current_user)) -> User:
        if not any(role in user.roles for role in required_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Access denied. Required role(s): {required_roles}. "
                    f"Your roles: {user.roles}."
                ),
            )
        return user

    return _enforce
