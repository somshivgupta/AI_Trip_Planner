"""
app.py — AI Trip Planner with SQLite Chat History & Keycloak IAM.
"""

import uuid
import streamlit as st

from oidc import (
    handle_oidc_callback,
    render_login_page,
    is_authenticated,
    ensure_token_fresh,
    logout,
)
from api_client import ApiClient
from history_db import (
    get_user_sessions,
    get_session_messages,
    save_message,
    delete_session,
)

# ---------------------------------------------------------------------------
# Page config — must be the first Streamlit call
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="AI Trip Planner",
    page_icon="🧭",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Step 1: Handle OIDC callback (code exchange)
# ---------------------------------------------------------------------------

handle_oidc_callback()

# ---------------------------------------------------------------------------
# Step 2: Gate — if not authenticated, show the login page and stop.
# ---------------------------------------------------------------------------

if not is_authenticated():
    render_login_page()
    st.stop()

# ---------------------------------------------------------------------------
# Step 3: Ensure the token is still valid (refresh if needed).
# ---------------------------------------------------------------------------

if not ensure_token_fresh():
    st.warning("Your session has expired. Please sign in again.")
    st.rerun()

# ---------------------------------------------------------------------------
# Step 4: User Identity & SQLite Session State
# ---------------------------------------------------------------------------

user_id: str = st.session_state.get("username") or st.session_state.get("email") or "traveler"
display_name: str = st.session_state.get("full_name") or user_id
email: str = st.session_state.get("email", "")

if "thread_id" not in st.session_state:
    recent_sessions = get_user_sessions(user_id)
    if recent_sessions:
        latest = recent_sessions[0]
        st.session_state.thread_id = latest["session_id"]
        st.session_state.messages = [
            {"role": m["role"], "content": m["content"]}
            for m in get_session_messages(latest["session_id"])
        ]
    else:
        st.session_state.thread_id = str(uuid.uuid4())
        st.session_state.messages = []

# ---------------------------------------------------------------------------
# Step 5: Clean Sidebar — New Chat, Recent Chats, Profile, Sign Out
# ---------------------------------------------------------------------------

with st.sidebar:
    st.title("🧭 Travel Planner")
    st.markdown(f"**👤 {display_name}**")
    if email and email != display_name:
        st.caption(email)

    st.divider()

    # New Chat Button
    if st.button("＋ New Chat", use_container_width=True, type="primary"):
        st.session_state.thread_id = str(uuid.uuid4())
        st.session_state.messages = []
        st.rerun()

    st.divider()

    # Recent Chats History from SQLite
    st.markdown("### 🕒 Recent Chats")
    sessions = get_user_sessions(user_id)

    if not sessions:
        st.caption("No saved chats yet. Start planning a trip below!")
    else:
        for sess in sessions:
            sid = sess["session_id"]
            is_active = (sid == st.session_state.thread_id)
            title_text = sess["title"] or "Trip Plan"
            btn_label = f"✈️ {title_text}" if is_active else f"🗺️ {title_text}"

            col_btn, col_del = st.columns([5, 1])
            with col_btn:
                if st.button(
                    btn_label,
                    key=f"chat_{sid}",
                    use_container_width=True,
                    type="primary" if is_active else "secondary",
                ):
                    st.session_state.thread_id = sid
                    st.session_state.messages = [
                        {"role": m["role"], "content": m["content"]}
                        for m in get_session_messages(sid)
                    ]
                    st.rerun()

            with col_del:
                if st.button("✕", key=f"del_{sid}", help="Delete chat"):
                    delete_session(sid)
                    if st.session_state.thread_id == sid:
                        st.session_state.thread_id = str(uuid.uuid4())
                        st.session_state.messages = []
                    st.rerun()

    st.divider()

    if st.button("🚪 Sign Out", use_container_width=True):
        logout()

    st.caption("AI Trip Planner v1.0 • Keycloak Secured")


# ---------------------------------------------------------------------------
# Step 6: Main AI Trip Planner Chat Interface
# ---------------------------------------------------------------------------

st.title("🗺️ AI Trip Planner")
st.caption(f"Welcome back, **{display_name}**! Type your destination and preferences below to generate a detailed itinerary.")

if not st.session_state.messages:
    st.markdown(
        """
        ### ✈️ Where would you like to travel?
        Ask the AI Travel Agent to create a complete plan for any destination worldwide:
        - 🏖️ *"Plan a 5-day vacation to Goa for 2 people with a budget of ₹40,000"*
        - 🏔️ *"Plan a 7-day scenic trip to Manali with off-beat places"*
        - 🏰 *"Plan a 4-day weekend trip to Jaipur with heritage hotels & food recommendations"*
        """
    )

# Display chat message history
for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

# Chat input at bottom
user_input = st.chat_input("Where do you want to visit? (e.g. Plan a 5-day trip to Goa)...")

if user_input and user_input.strip():
    # Append & display user prompt
    st.session_state.messages.append({
        "role": "user",
        "content": user_input,
    })

    # Save user message into SQLite
    save_message(
        session_id=st.session_state.thread_id,
        user_id=user_id,
        role="user",
        content=user_input,
    )

    with st.chat_message("user"):
        st.markdown(user_input)

    # Invoke backend AI Agent
    with st.chat_message("assistant"):
        with st.spinner("🤖 AI Travel Agent is searching attractions, checking live weather, hotels and calculating budget..."):
            try:
                client = ApiClient(timeout=180.0)
                payload = {
                    "question": user_input,
                    "thread_id": st.session_state.thread_id,
                }

                resp = client.post("/api/trip/plan", json=payload)

                if resp and "answer" in resp:
                    answer = resp["answer"]
                    st.markdown(answer)

                    # Save assistant response to SQLite
                    save_message(
                        session_id=st.session_state.thread_id,
                        user_id=user_id,
                        role="assistant",
                        content=answer,
                    )

                    st.session_state.messages.append({
                        "role": "assistant",
                        "content": answer,
                    })
                    st.rerun()
                else:
                    st.error("No itinerary was returned from the server.")

            except Exception as e:
                st.error(f"Failed to generate travel itinerary: {e}")

# ── Footer Disclaimer ─────────────────────────────────────────────────────────

st.divider()
st.caption(
    "⚠️ AI-generated travel plans may vary. Please verify operating hours, bookings, and prices before traveling."
)
