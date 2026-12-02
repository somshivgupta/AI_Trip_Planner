"""
AI Trip Planner — Streamlit frontend with Keycloak OIDC authentication.

Authentication flow:
  1. User lands on the app → not logged in → login form is shown.
  2. User enters credentials → direct-access grant (Resource Owner Password)
     is used to exchange username/password for tokens directly via Keycloak.
  3. Access token is stored in st.session_state and sent as a Bearer header
     on every backend API call.
  4. The sidebar shows the logged-in user's name and roles.
  5. A "Logout" button clears the session.

Note: Direct-access grants (Resource Owner Password Credentials) work for
Streamlit because there is no browser redirect capability. The Keycloak
client must have "Direct Access Grants Enabled" = true (already set in
realm-export.json).
"""

import os
import time
import streamlit as st
import requests
import uuid

# ---------------------------------------------------------------------------
# Config from environment (injected by docker-compose)
# ---------------------------------------------------------------------------

BASE_URL = os.getenv("BACKEND_URL", "http://localhost:8000")
KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
KEYCLOAK_REALM = os.getenv("KEYCLOAK_REALM", "trip-planner")
KEYCLOAK_CLIENT_ID = os.getenv("KEYCLOAK_CLIENT_ID", "trip-planner-frontend")

TOKEN_URL = (
    f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}"
    "/protocol/openid-connect/token"
)
USERINFO_URL = (
    f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}"
    "/protocol/openid-connect/userinfo"
)
LOGOUT_URL = (
    f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}"
    "/protocol/openid-connect/logout"
)


# ---------------------------------------------------------------------------
# Keycloak helpers
# ---------------------------------------------------------------------------

def keycloak_login(username: str, password: str) -> dict | None:
    """
    Exchange username/password for a Keycloak token set.
    Returns the token response dict or None on failure.
    """
    try:
        resp = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "password",
                "client_id": KEYCLOAK_CLIENT_ID,
                "username": username,
                "password": password,
                "scope": "openid profile email",
            },
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json()
        return None
    except requests.exceptions.RequestException:
        return None


def keycloak_refresh(refresh_token: str) -> dict | None:
    """Use the refresh token to get a new access token silently."""
    try:
        resp = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "client_id": KEYCLOAK_CLIENT_ID,
                "refresh_token": refresh_token,
            },
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json()
        return None
    except requests.exceptions.RequestException:
        return None


def keycloak_logout(refresh_token: str) -> None:
    """Revoke the session on Keycloak."""
    try:
        requests.post(
            LOGOUT_URL,
            data={
                "client_id": KEYCLOAK_CLIENT_ID,
                "refresh_token": refresh_token,
            },
            timeout=5,
        )
    except requests.exceptions.RequestException:
        pass  # Best-effort logout


def get_roles_from_token(token_data: dict) -> list[str]:
    """
    Decode the access token payload (without signature verification —
    verification is done on the backend) to extract realm roles for
    display purposes only.
    """
    import base64
    import json

    try:
        access_token = token_data.get("access_token", "")
        # JWT payload is the second segment, base64url-encoded
        payload_b64 = access_token.split(".")[1]
        # Pad to a multiple of 4
        padding = 4 - len(payload_b64) % 4
        payload_b64 += "=" * (padding % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        return payload.get("realm_access", {}).get("roles", [])
    except Exception:
        return []


def ensure_token_fresh() -> bool:
    """
    Check if the access token is about to expire (< 60 s remaining)
    and refresh it if so. Returns False if the session should be cleared.
    """
    token_data = st.session_state.get("token_data")
    if not token_data:
        return False

    expires_at = st.session_state.get("token_expires_at", 0)
    if time.time() < expires_at - 60:
        return True  # Still valid

    # Try to refresh
    new_token = keycloak_refresh(token_data.get("refresh_token", ""))
    if new_token:
        st.session_state.token_data = new_token
        st.session_state.token_expires_at = (
            time.time() + new_token.get("expires_in", 300)
        )
        st.session_state.roles = get_roles_from_token(new_token)
        return True

    return False  # Refresh failed — force re-login


def clear_auth_session() -> None:
    """Remove all authentication keys from session state."""
    for key in ("token_data", "token_expires_at", "username", "roles", "logged_in"):
        st.session_state.pop(key, None)


# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="Travel Planner Agent",
    page_icon="🗺️",
    layout="centered",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Session state defaults
# ---------------------------------------------------------------------------

if "messages" not in st.session_state:
    st.session_state.messages = []

if "thread_id" not in st.session_state:
    st.session_state.thread_id = str(uuid.uuid4())

if "logged_in" not in st.session_state:
    st.session_state.logged_in = False

# ---------------------------------------------------------------------------
# LOGIN PAGE
# ---------------------------------------------------------------------------

if not st.session_state.logged_in:
    st.title("🗺️ AI Trip Planner")
    st.subheader("Sign in to continue")

    with st.form("login_form"):
        username_input = st.text_input("Username")
        password_input = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign In", use_container_width=True)

    if submitted:
        if not username_input or not password_input:
            st.error("Please enter both username and password.")
        else:
            with st.spinner("Signing in…"):
                token_data = keycloak_login(username_input, password_input)

            if token_data:
                st.session_state.token_data = token_data
                st.session_state.token_expires_at = (
                    time.time() + token_data.get("expires_in", 300)
                )
                st.session_state.username = username_input
                st.session_state.roles = get_roles_from_token(token_data)
                st.session_state.logged_in = True
                st.rerun()
            else:
                st.error("Invalid username or password. Please try again.")

    st.divider()
    st.caption(
        "Don't have an account? Contact your administrator or register "
        "via the Keycloak portal."
    )
    st.stop()


# ---------------------------------------------------------------------------
# Token freshness check — if expired and cannot refresh, force re-login
# ---------------------------------------------------------------------------

if not ensure_token_fresh():
    st.warning("Your session has expired. Please sign in again.")
    clear_auth_session()
    st.rerun()


# ---------------------------------------------------------------------------
# AUTHENTICATED APP
# ---------------------------------------------------------------------------

access_token = st.session_state.token_data["access_token"]
username = st.session_state.get("username", "User")
roles = st.session_state.get("roles", [])
is_admin = "admin" in roles

# ---------------- SIDEBAR ----------------

with st.sidebar:
    st.title("🧭 Travel Planner")

    st.divider()

    # User info
    st.markdown(f"👤 **{username}**")
    role_label = "🛡️ Admin" if is_admin else "🧳 Traveler"
    st.caption(role_label)

    st.divider()

    if st.button("＋ New Chat", use_container_width=True):
        st.session_state.messages = []
        st.session_state.thread_id = str(uuid.uuid4())
        st.rerun()

    # Admin panel link
    if is_admin:
        st.divider()
        if st.button("📊 Usage Stats", use_container_width=True):
            with st.spinner("Fetching stats…"):
                try:
                    stats_resp = requests.get(
                        f"{BASE_URL}/admin/stats",
                        headers={"Authorization": f"Bearer {access_token}"},
                        timeout=10,
                    )
                    if stats_resp.status_code == 200:
                        stats = stats_resp.json()
                        st.info(
                            f"**Total queries:** {stats['total_queries']}\n\n"
                            f"**By role:** {stats['queries_by_role']}"
                        )
                    else:
                        st.error(f"Failed to fetch stats ({stats_resp.status_code})")
                except Exception as exc:
                    st.error(f"Error: {exc}")

    st.divider()

    if st.button("🚪 Sign Out", use_container_width=True):
        refresh_token = st.session_state.token_data.get("refresh_token", "")
        keycloak_logout(refresh_token)
        clear_auth_session()
        st.session_state.messages = []
        st.session_state.thread_id = str(uuid.uuid4())
        st.rerun()

    st.divider()
    st.caption("Your AI-powered travel assistant")


# ---------------- MAIN CHAT ----------------

st.title("🗺️ Travel Planner")

if not st.session_state.messages:
    st.markdown("### How can I help you plan your next trip?")
    st.caption("Ask me about destinations, itineraries, weather, budgets and more.")

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

user_input = st.chat_input("Ask me anything about your trip...")

if user_input and user_input.strip():

    st.session_state.messages.append({"role": "user", "content": user_input})

    with st.chat_message("user"):
        st.markdown(user_input)

    with st.chat_message("assistant"):
        with st.spinner("Planning your trip..."):
            try:
                payload = {
                    "question": user_input,
                    "thread_id": st.session_state.thread_id,
                }

                response = requests.post(
                    f"{BASE_URL}/query",
                    json=payload,
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=180,
                )

                if response.status_code == 200:
                    answer = response.json().get("answer", "No answer returned.")
                    st.markdown(answer)
                    st.session_state.messages.append(
                        {"role": "assistant", "content": answer}
                    )

                elif response.status_code == 401:
                    st.error("Your session expired mid-request. Please sign in again.")
                    clear_auth_session()
                    st.rerun()

                elif response.status_code == 403:
                    st.error("You don't have permission to use this feature.")

                else:
                    st.error(
                        f"Request failed ({response.status_code}): {response.text}"
                    )

            except requests.exceptions.Timeout:
                st.error("The request timed out. Please try again.")

            except requests.exceptions.RequestException as exc:
                st.error(f"Could not connect to the API: {exc}")

            except Exception as exc:
                st.error(f"An unexpected error occurred: {exc}")


# ---------------- DISCLAIMER ----------------

st.divider()
st.caption(
    "AI-generated travel information may contain errors. "
    "Please verify prices, availability and travel details before booking."
)
