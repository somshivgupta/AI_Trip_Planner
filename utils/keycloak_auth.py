"""
Keycloak JWT validation and RBAC helpers for the FastAPI backend.

Flow:
  1. Fetch Keycloak's JWKS (public keys) once at startup, cache them.
  2. On each request, decode and verify the Bearer JWT.
  3. Extract realm roles from the token payload.
  4. FastAPI dependencies enforce required roles per route.
"""

import os
import logging
from functools import lru_cache
from typing import Optional

import httpx
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt
from jose.exceptions import ExpiredSignatureError

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config (injected via environment variables set in docker-compose.yml)
# ---------------------------------------------------------------------------

KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
KEYCLOAK_REALM = os.getenv("KEYCLOAK_REALM", "trip-planner")
KEYCLOAK_CLIENT_ID = os.getenv("KEYCLOAK_CLIENT_ID", "trip-planner-backend")

# OIDC discovery and JWKS URLs
OIDC_DISCOVERY_URL = (
    f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/.well-known/openid-configuration"
)
JWKS_URL = (
    f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/certs"
)

# ---------------------------------------------------------------------------
# JWKS cache — fetched once per process lifetime
# ---------------------------------------------------------------------------

_jwks_cache: Optional[dict] = None


async def get_jwks() -> dict:
    """Fetch and cache Keycloak's JSON Web Key Set."""
    global _jwks_cache
    if _jwks_cache is not None:
        return _jwks_cache

    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(JWKS_URL, timeout=10)
            resp.raise_for_status()
            _jwks_cache = resp.json()
            logger.info("JWKS fetched successfully from %s", JWKS_URL)
            return _jwks_cache
        except httpx.HTTPError as exc:
            logger.error("Failed to fetch JWKS: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to reach Keycloak for token validation.",
            )


def invalidate_jwks_cache() -> None:
    """Force a JWKS refresh on the next request (e.g., after key rotation)."""
    global _jwks_cache
    _jwks_cache = None


# ---------------------------------------------------------------------------
# Token validation
# ---------------------------------------------------------------------------

_bearer_scheme = HTTPBearer(auto_error=True)


async def _decode_token(token: str) -> dict:
    """Validate the JWT signature, expiry, and audience. Return the payload."""
    jwks = await get_jwks()

    try:
        payload = jwt.decode(
            token,
            jwks,
            algorithms=["RS256"],
            audience=KEYCLOAK_CLIENT_ID,
            options={"verify_at_hash": False},
        )
        return payload

    except ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except JWTError as exc:
        logger.warning("JWT validation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or malformed token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer_scheme),
) -> dict:
    """
    Dependency: validates the Bearer token and returns the token payload.

    The payload includes standard OIDC claims (sub, email, preferred_username)
    and Keycloak realm roles under payload["realm_access"]["roles"].
    """
    return await _decode_token(credentials.credentials)


def require_roles(*required_roles: str):
    """
    Dependency factory: ensures the authenticated user has ALL of the
    specified realm roles.

    Usage:
        @app.post("/admin/something")
        async def admin_route(user=Depends(require_roles("admin"))):
            ...
    """

    async def _check_roles(
        user: dict = Depends(get_current_user),
    ) -> dict:
        realm_access = user.get("realm_access", {})
        user_roles: list[str] = realm_access.get("roles", [])

        missing = [r for r in required_roles if r not in user_roles]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Access denied. Required role(s): "
                    f"{', '.join(required_roles)}. "
                    f"Your roles: {', '.join(user_roles) or 'none'}."
                ),
            )
        return user

    return _check_roles


def get_user_roles(user: dict) -> list[str]:
    """Extract the list of realm roles from a decoded token payload."""
    return user.get("realm_access", {}).get("roles", [])
