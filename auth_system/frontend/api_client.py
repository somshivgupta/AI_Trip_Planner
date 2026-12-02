"""
api_client.py — Authenticated HTTP client for Streamlit → FastAPI calls.

Features:
  - Automatically injects the Bearer token from st.session_state.
  - Detects HTTP 401 → triggers a token refresh and retries the request once.
  - Renders a user-friendly Streamlit error on HTTP 403.
  - Raises or returns structured error info for all other failures.
"""

import logging
import os
from typing import Any, Optional

import httpx
import streamlit as st

from oidc import ensure_token_fresh, get_access_token, clear_session

logger = logging.getLogger(__name__)

BACKEND_URL: str = os.getenv("BACKEND_URL", "http://localhost:8000")


class ApiError(Exception):
    """Raised when the API returns a non-success status that is not handled inline."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"HTTP {status_code}: {detail}")


class ApiClient:
    """
    Thin wrapper around httpx that:
      - Builds request headers with the current Bearer token.
      - Retries on 401 after a silent token refresh.
      - Displays Streamlit error banners for 403 Forbidden.

    Usage:
        client = ApiClient()
        data = client.get("/api/data")
        report = client.post("/api/reports/generate", json={...})
    """

    def __init__(self, timeout: float = 30.0):
        self.base_url = BACKEND_URL.rstrip("/")
        self.timeout = timeout

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _auth_headers(self) -> dict[str, str]:
        token = get_access_token()
        if not token:
            raise ApiError(401, "No access token in session. Please sign in.")
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    def _handle_response(self, resp: httpx.Response) -> Any:
        """
        Inspect the response status and return parsed JSON on success.
        Raises ApiError for 4xx/5xx codes, with special Streamlit
        rendering for 403.
        """
        if resp.status_code == 200:
            return resp.json()

        if resp.status_code == 204:
            return None

        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text

        if resp.status_code == 403:
            st.error(
                f"🚫 **Access Denied (403)**\n\n{detail}\n\n"
                "You don't have the required role to perform this action."
            )
            raise ApiError(403, detail)

        raise ApiError(resp.status_code, detail)

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[dict] = None,
        params: Optional[dict] = None,
        _retry: bool = True,
    ) -> Any:
        """
        Execute an HTTP request with automatic 401 → refresh → retry.

        Parameters
        ----------
        method   : HTTP verb ("GET", "POST", "DELETE", …)
        path     : API path, e.g. "/api/data"
        json     : Request body serialized as JSON
        params   : URL query parameters
        _retry   : Internal flag — prevents infinite recursion on retry
        """
        # Proactively refresh if token is near expiry
        ensure_token_fresh()

        url = f"{self.base_url}{path}"

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.request(
                    method,
                    url,
                    headers=self._auth_headers(),
                    json=json,
                    params=params,
                )
        except httpx.TimeoutException:
            st.error("⏱️ Request timed out. The backend may be busy — please try again.")
            raise ApiError(408, "Request timed out.")
        except httpx.RequestError as exc:
            st.error(f"🔌 Could not connect to the API: {exc}")
            raise ApiError(503, str(exc))

        if resp.status_code == 401 and _retry:
            logger.info("Received 401 — attempting token refresh before retry")
            if ensure_token_fresh():
                # Token was refreshed; retry the request exactly once
                return self._request(method, path, json=json, params=params, _retry=False)
            else:
                # Refresh failed — session is gone
                st.warning("⚠️ Your session has expired. Please sign in again.")
                clear_session()
                st.rerun()

        return self._handle_response(resp)

    # ------------------------------------------------------------------
    # Public HTTP methods
    # ------------------------------------------------------------------

    def get(self, path: str, params: Optional[dict] = None) -> Any:
        return self._request("GET", path, params=params)

    def post(self, path: str, json: Optional[dict] = None) -> Any:
        return self._request("POST", path, json=json)

    def delete(self, path: str) -> Any:
        return self._request("DELETE", path)
