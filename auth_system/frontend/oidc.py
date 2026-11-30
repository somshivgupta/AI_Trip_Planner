"""
oidc.py — OIDC Authorization Code Flow with PKCE for Streamlit.

How the flow works in Streamlit:

  1. User clicks "Sign in with Keycloak".
  2. We generate a PKCE code_verifier + code_challenge and a random `state`.
     Both are saved to st.session_state so they survive the redirect.
  3. We redirect the user's browser to Keycloak's /auth endpoint via
     st.markdown with an HTML meta-refresh (Streamlit has no server-side
     redirect primitive).
  4. Keycloak authenticates the user and redirects back to
     http://localhost:8501/?code=<CODE>&state=<STATE>.
  5. On the next Streamlit run, we detect `code` in st.query_params,
     validate the `state`, exchange the code for tokens via httpx,
     decode the id_token payload (without re-verifying — the backend does
     that for API calls), store everything in st.session_state, then
     clear the query params to get a clean URL.
  6. On subsequent runs, we check token expiry and refresh silently.
  7. Logout clears session state and redirects to Keycloak's end_session
     endpoint with `id_token_hint` and `post_logout_redirect_uri`.
"""

import base64
import hashlib
import json
import logging
import os
import secrets
import time
from typing import Optional
from urllib.parse import urlencode

import httpx
import streamlit as st

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

KEYCLOAK_URL: str = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
KEYCLOAK_INTERNAL_URL: str = os.getenv("KEYCLOAK_INTERNAL_URL", "http://keycloak:8080")
KEYCLOAK_REALM: str = os.getenv("KEYCLOAK_REALM", "app-realm")
KEYCLOAK_CLIENT_ID: str = os.getenv("KEYCLOAK_CLIENT_ID", "streamlit-client")
APP_BASE_URL: str = os.getenv("APP_BASE_URL", "http://localhost:8501")
KEYCLOAK_ADMIN_USER: str = os.getenv("KEYCLOAK_ADMIN_USER", "admin")
KEYCLOAK_ADMIN_PASSWORD: str = os.getenv("KEYCLOAK_ADMIN_PASSWORD", "admin")

_BASE = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect"
_INTERNAL_BASE = f"{KEYCLOAK_INTERNAL_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect"
AUTH_URL = f"{_BASE}/auth"
TOKEN_URL = f"{_INTERNAL_BASE}/token"
LOGOUT_URL = f"{_BASE}/logout"

# Token refresh if <60 s remaining
REFRESH_THRESHOLD_SECONDS = 60


# ---------------------------------------------------------------------------
# PKCE helpers
# ---------------------------------------------------------------------------

def _generate_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) using S256."""
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return code_verifier, code_challenge


# ---------------------------------------------------------------------------
# JWT payload decoder (no signature check — display only)
# ---------------------------------------------------------------------------

def _decode_jwt_payload(token: str) -> dict:
    """
    Base64url-decode the JWT payload segment.
    This is used only for reading claims (username, email, roles, exp)
    for display/session purposes. Cryptographic verification is done by
    the FastAPI backend on every API call.
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        payload_b64 = parts[1]
        # Restore padding
        padding = 4 - len(payload_b64) % 4
        payload_b64 += "=" * (padding % 4)
        return json.loads(base64.urlsafe_b64decode(payload_b64))
    except Exception as exc:
        logger.warning("Failed to decode JWT payload: %s", exc)
        return {}


def _extract_roles(payload: dict) -> list[str]:
    """Extract realm roles from the decoded access token payload."""
    return payload.get("realm_access", {}).get("roles", [])


# ---------------------------------------------------------------------------
# Keycloak token exchange
# ---------------------------------------------------------------------------

def _exchange_code_for_tokens(code: str, code_verifier: str) -> Optional[dict]:
    """
    Exchange an authorization code for a token set using PKCE.
    Returns the full token response dict, or None on failure.
    """
    try:
        with httpx.Client(timeout=15) as client:
            resp = client.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "client_id": KEYCLOAK_CLIENT_ID,
                    "code": code,
                    "redirect_uri": APP_BASE_URL,
                    "code_verifier": code_verifier,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code == 200:
            return resp.json()
        logger.error(
            "Token exchange failed: %s — %s", resp.status_code, resp.text
        )
        return None
    except httpx.RequestError as exc:
        logger.error("Token exchange network error: %s", exc)
        return None


def _refresh_tokens(refresh_token: str) -> Optional[dict]:
    """
    Use a refresh token to obtain a new token set.
    Returns updated token response dict, or None on failure.
    """
    try:
        with httpx.Client(timeout=15) as client:
            resp = client.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "client_id": KEYCLOAK_CLIENT_ID,
                    "refresh_token": refresh_token,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code == 200:
            return resp.json()
        logger.warning(
            "Token refresh failed: %s — %s", resp.status_code, resp.text
        )
        return None
    except httpx.RequestError as exc:
        logger.error("Token refresh network error: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Session helpers
# ---------------------------------------------------------------------------

def _store_tokens(token_response: dict) -> None:
    """Persist token set and decoded claims in st.session_state."""
    access_token: str = token_response["access_token"]
    payload = _decode_jwt_payload(access_token)

    st.session_state["access_token"] = access_token
    st.session_state["refresh_token"] = token_response.get("refresh_token", "")
    st.session_state["id_token"] = token_response.get("id_token", "")
    st.session_state["token_exp"] = payload.get("exp", 0)
    st.session_state["username"] = payload.get("preferred_username", "")
    st.session_state["email"] = payload.get("email", "")
    st.session_state["full_name"] = (
        payload.get("name")
        or f"{payload.get('given_name', '')} {payload.get('family_name', '')}".strip()
        or payload.get("preferred_username", "")
    )
    st.session_state["roles"] = _extract_roles(payload)
    st.session_state["authenticated"] = True


def clear_session() -> None:
    """Remove all authentication keys from session state."""
    for key in (
        "access_token", "refresh_token", "id_token", "token_exp",
        "username", "email", "full_name", "roles", "authenticated",
        "pkce_verifier", "oauth_state",
    ):
        st.session_state.pop(key, None)


def is_authenticated() -> bool:
    return st.session_state.get("authenticated", False)


def get_access_token() -> str:
    return st.session_state.get("access_token", "")


def get_roles() -> list[str]:
    return st.session_state.get("roles", [])


def has_role(role: str) -> bool:
    return role in get_roles()


# ---------------------------------------------------------------------------
# Token refresh
# ---------------------------------------------------------------------------

def ensure_token_fresh() -> bool:
    """
    Check token expiry. Refresh silently if < REFRESH_THRESHOLD_SECONDS remain.
    Returns True if the session is valid, False if the user must re-authenticate.
    """
    if not is_authenticated():
        return False

    exp: int = st.session_state.get("token_exp", 0)
    remaining = exp - time.time()

    if remaining > REFRESH_THRESHOLD_SECONDS:
        return True  # Still valid, nothing to do

    logger.info("Access token expires in %.0fs — attempting refresh", remaining)
    refresh_token = st.session_state.get("refresh_token", "")
    if not refresh_token:
        return False

    new_tokens = _refresh_tokens(refresh_token)
    if new_tokens:
        _store_tokens(new_tokens)
        logger.info("Token refreshed successfully for %s", st.session_state.get("username"))
        return True

    logger.warning("Token refresh failed — clearing session")
    clear_session()
    return False


# ---------------------------------------------------------------------------
# Direct credentials login (In-App Login Form)
# ---------------------------------------------------------------------------

def login_with_credentials(username: str, password: str) -> tuple[bool, str]:
    """
    Authenticate directly with Keycloak using Resource Owner Password Credentials.
    Returns (True, "") on success, or (False, error_message) on failure.
    """
    if not username or not password:
        return False, "Please enter both username and password."

    candidate_urls = [
        f"{KEYCLOAK_INTERNAL_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token",
        f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token",
    ]

    for token_url in candidate_urls:
        try:
            with httpx.Client(timeout=10) as client:
                resp = client.post(
                    token_url,
                    data={
                        "grant_type": "password",
                        "client_id": KEYCLOAK_CLIENT_ID,
                        "username": username,
                        "password": password,
                        "scope": "openid profile email",
                    },
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )

            if resp.status_code == 200:
                token_data = resp.json()
                _store_tokens(token_data)
                return True, ""

            err_data = {}
            try:
                err_data = resp.json()
            except Exception:
                pass

            err_code = err_data.get("error", "")
            err_desc = err_data.get("error_description", "")

            if err_code == "invalid_grant":
                return False, "Invalid username or password. Please try again."
            elif err_code == "unauthorized_client":
                return False, f"Keycloak client '{KEYCLOAK_CLIENT_ID}' must have 'Direct access grants' enabled."
            else:
                return False, err_desc or f"Authentication failed (HTTP {resp.status_code})."

        except httpx.ConnectError:
            continue
        except Exception as exc:
            logger.error("Login request error: %s", exc)
            return False, f"Connection error: {exc}"

    return False, "Could not connect to Keycloak service."


# ---------------------------------------------------------------------------
# Keycloak Admin API & User Registration
# ---------------------------------------------------------------------------

def _get_admin_token() -> Optional[str]:
    """Obtain an admin access token from Keycloak master realm."""
    candidate_urls = [
        f"{KEYCLOAK_INTERNAL_URL}/realms/master/protocol/openid-connect/token",
        f"{KEYCLOAK_URL}/realms/master/protocol/openid-connect/token",
    ]
    for token_url in candidate_urls:
        try:
            with httpx.Client(timeout=10) as client:
                resp = client.post(
                    token_url,
                    data={
                        "grant_type": "password",
                        "client_id": "admin-cli",
                        "username": KEYCLOAK_ADMIN_USER,
                        "password": KEYCLOAK_ADMIN_PASSWORD,
                    },
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                if resp.status_code == 200:
                    return resp.json().get("access_token")
                logger.error("Admin token request failed (%s): %s", resp.status_code, resp.text)
        except httpx.ConnectError:
            continue
        except Exception as exc:
            logger.error("Error connecting to admin token endpoint: %s", exc)
    return None


def register_user(
    username: str,
    email: str,
    password: str,
    first_name: str = "",
    last_name: str = "",
) -> tuple[bool, str]:
    """
    Register a new user in Keycloak using Keycloak's Admin REST API.
    Upon creation, the user inherits the 'USER' role automatically via default realm roles.
    Then immediately logs the user in.
    Returns (True, "") on success, or (False, error_message) on failure.
    """
    username = username.strip()
    email = email.strip()
    password = password.strip()

    if not username:
        return False, "Username is required."
    if len(username) < 3:
        return False, "Username must be at least 3 characters long."
    if not email or "@" not in email:
        return False, "Please enter a valid email address."
    if not password:
        return False, "Password is required."
    if len(password) < 6:
        return False, "Password must be at least 6 characters long."

    admin_token = _get_admin_token()
    if not admin_token:
        return False, "Could not obtain Keycloak admin authorization to create user."

    user_payload = {
        "username": username,
        "email": email,
        "firstName": first_name.strip() or username,
        "lastName": last_name.strip(),
        "enabled": True,
        "emailVerified": True,
        "credentials": [
            {
                "type": "password",
                "value": password,
                "temporary": False,
            }
        ],
    }

    candidate_urls = [
        f"{KEYCLOAK_INTERNAL_URL}/admin/realms/{KEYCLOAK_REALM}/users",
        f"{KEYCLOAK_URL}/admin/realms/{KEYCLOAK_REALM}/users",
    ]

    for create_url in candidate_urls:
        try:
            with httpx.Client(timeout=10) as client:
                resp = client.post(
                    create_url,
                    json=user_payload,
                    headers={
                        "Authorization": f"Bearer {admin_token}",
                        "Content-Type": "application/json",
                    },
                )

                if resp.status_code == 201:
                    logger.info("Successfully registered user '%s' in realm '%s'", username, KEYCLOAK_REALM)
                    # Automatically log in the user
                    time.sleep(0.3)
                    login_ok, login_err = login_with_credentials(username, password)
                    if login_ok:
                        return True, ""
                    # Retry once if needed
                    time.sleep(0.5)
                    login_ok, login_err = login_with_credentials(username, password)
                    if login_ok:
                        return True, ""
                    return True, "Account created! Please switch to the Sign In tab to log in."

                if resp.status_code == 409:
                    err_json = {}
                    try:
                        err_json = resp.json()
                    except Exception:
                        pass
                    msg = err_json.get("errorMessage", "A user with this username or email already exists.")
                    return False, msg

                err_msg = resp.text
                try:
                    err_msg = resp.json().get("errorMessage", resp.text)
                except Exception:
                    pass
                return False, f"Registration failed (HTTP {resp.status_code}): {err_msg}"

        except httpx.ConnectError:
            continue
        except Exception as exc:
            logger.error("Error creating user: %s", exc)
            return False, f"Connection error during registration: {exc}"

    return False, "Could not reach Keycloak to create user account."


# ---------------------------------------------------------------------------
# Login & Registration Page (In-App Tabs)
# ---------------------------------------------------------------------------

def render_login_page() -> None:
    """
    Render an in-app authentication page with tabs for Sign In and Create Account.
    """
    col1, col2, col3 = st.columns([1, 2, 1])

    with col2:
        st.markdown(
            """
            <div style="text-align: center; margin-top: 1.5rem; margin-bottom: 1.5rem;">
                <h1>🧭 AI Trip Planner</h1>
                <p style="color: #888;">Plan personalized travel itineraries powered by AI</p>
            </div>
            """,
            unsafe_allow_html=True,
        )

        tab_login, tab_register = st.tabs(["🔑 Sign In", "📝 Create Account"])

        with tab_login:
            with st.form("login_form", clear_on_submit=False):
                st.subheader("Welcome Back")
                username_input = st.text_input(
                    "Username",
                    placeholder="Enter your username or email",
                    key="login_username",
                )
                password_input = st.text_input(
                    "Password",
                    type="password",
                    placeholder="Enter your password",
                    key="login_password",
                )
                submit_btn = st.form_submit_button(
                    "Sign In",
                    use_container_width=True,
                    type="primary",
                )

                if submit_btn:
                    if not username_input.strip() or not password_input:
                        st.warning("Please provide both username and password.")
                    else:
                        with st.spinner("Signing in..."):
                            success, err = login_with_credentials(
                                username_input.strip(),
                                password_input,
                            )
                            if success:
                                st.success("Signed in successfully!")
                                st.rerun()
                            else:
                                st.error(err)

        with tab_register:
            with st.form("register_form", clear_on_submit=False):
                st.subheader("Join as a Traveler")
                reg_name = st.text_input(
                    "Full Name",
                    placeholder="e.g. Alice Smith",
                    key="reg_name",
                )
                reg_username = st.text_input(
                    "Choose Username",
                    placeholder="e.g. alicesmith",
                    key="reg_username",
                )
                reg_email = st.text_input(
                    "Email Address",
                    placeholder="e.g. alice@example.com",
                    key="reg_email",
                )
                reg_password = st.text_input(
                    "Choose Password",
                    type="password",
                    placeholder="Minimum 6 characters",
                    key="reg_password",
                )
                reg_confirm = st.text_input(
                    "Confirm Password",
                    type="password",
                    placeholder="Repeat your password",
                    key="reg_confirm",
                )

                reg_btn = st.form_submit_button(
                    "Create Account & Start Planning",
                    use_container_width=True,
                    type="primary",
                )

                if reg_btn:
                    if not reg_username.strip():
                        st.warning("Please choose a username.")
                    elif not reg_email.strip() or "@" not in reg_email:
                        st.warning("Please enter a valid email address.")
                    elif not reg_password:
                        st.warning("Please enter a password.")
                    elif len(reg_password) < 6:
                        st.warning("Password must be at least 6 characters.")
                    elif reg_password != reg_confirm:
                        st.error("Passwords do not match. Please verify your password.")
                    else:
                        parts = reg_name.strip().split(" ", 1)
                        first_name = parts[0] if parts and parts[0] else reg_username.strip()
                        last_name = parts[1] if len(parts) > 1 else ""

                        with st.spinner("Creating your traveler account..."):
                            success, msg = register_user(
                                username=reg_username.strip(),
                                email=reg_email.strip(),
                                password=reg_password,
                                first_name=first_name,
                                last_name=last_name,
                            )
                            if success:
                                st.success("🎉 Account created successfully! Logging you in...")
                                st.rerun()
                            else:
                                st.error(msg)

        st.divider()
        st.caption("🔒 Authentication & RBAC managed by Keycloak IAM")


# ---------------------------------------------------------------------------
# Callback handler — call this BEFORE render_login_page()
# ---------------------------------------------------------------------------

def handle_oidc_callback() -> bool:
    """
    Detect and process a Keycloak authorization callback.

    Checks st.query_params for `code` and `state`. If found:
      - Validates state to prevent CSRF.
      - Exchanges the code for tokens using the stored PKCE verifier.
      - Stores tokens in session state.
      - Clears the query params (clean URL).

    Returns True if the callback was processed (regardless of success),
    False if no callback was present.
    """
    params = st.query_params.to_dict()
    code: Optional[str] = params.get("code")
    returned_state: Optional[str] = params.get("state")
    error: Optional[str] = params.get("error")

    if not code and not error:
        return False  # Not a callback — normal page load

    # Clear query params immediately so a page refresh doesn't re-process
    st.query_params.clear()

    if error:
        error_desc = params.get("error_description", "No description provided.")
        st.error(f"Keycloak authentication error: **{error}** — {error_desc}")
        return True

    # State validation (CSRF protection)
    expected_state = st.session_state.get("oauth_state")
    if not expected_state or returned_state != expected_state:
        st.error("Security error: OAuth state mismatch. Please try signing in again.")
        clear_session()
        return True

    code_verifier = st.session_state.get("pkce_verifier")
    if not code_verifier:
        st.error("PKCE verifier missing. Please try signing in again.")
        clear_session()
        return True

    with st.spinner("Completing sign-in…"):
        token_response = _exchange_code_for_tokens(code, code_verifier)

    if token_response:
        _store_tokens(token_response)
        # Clean up PKCE artifacts
        st.session_state.pop("pkce_verifier", None)
        st.session_state.pop("oauth_state", None)
        logger.info("Login successful for %s", st.session_state.get("username"))
        st.rerun()
    else:
        st.error("Failed to obtain tokens from Keycloak. Please try again.")

    return True


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------

def logout() -> None:
    """
    Sign out: clear local session state and return to login page.
    """
    clear_session()
    st.rerun()


# ---------------------------------------------------------------------------
# Role guard decorator for pages
# ---------------------------------------------------------------------------

def require_page_role(*roles: str, error_message: str = "") -> None:
    """
    Enforce a role requirement for the current page.
    If the authenticated user lacks all of the specified roles,
    display an access-denied message and stop rendering.

    Call at the top of any page file:
        require_page_role("ADMIN", "ANALYST")
    """
    if not is_authenticated():
        st.error("You must be signed in to view this page.")
        st.stop()

    if not any(has_role(r) for r in roles):
        st.error(
            error_message
            or f"🚫 Access denied. This page requires one of: {list(roles)}."
        )
        st.info(f"Your current roles: {get_roles()}")
        st.stop()
