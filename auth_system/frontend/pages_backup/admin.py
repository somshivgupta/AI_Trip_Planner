"""
pages/admin.py — System administration panel.
Requires ADMIN role.
"""

import streamlit as st
from oidc import require_page_role, ensure_token_fresh
from api_client import ApiClient, ApiError

# ── Auth guard ───────────────────────────────────────────────────────────────

require_page_role("ADMIN", error_message="🛡️ This page is restricted to ADMIN users only.")

if not ensure_token_fresh():
    st.warning("Session expired. Please sign in again.")
    st.rerun()

# ── Page ─────────────────────────────────────────────────────────────────────

st.title("🛡️ Admin Panel")
st.caption("System administration — destructive operations live here.")
st.divider()

st.warning(
    "⚠️ **Caution**: The actions on this page affect all users and cannot be undone.",
    icon="⚠️",
)

st.subheader("System Reset")
st.markdown(
    "Resets all system state. Use this only in emergencies or during maintenance windows."
)

confirm = st.checkbox("I understand this action is irreversible.")

if st.button("🔴 Reset System", type="primary", disabled=not confirm):
    with st.spinner("Sending reset command…"):
        try:
            client = ApiClient()
            result = client.delete("/api/admin/system/reset")
            if result:
                st.success(f"✅ {result.get('message', 'Reset initiated.')}")
                st.json(result)
        except ApiError:
            pass  # Error banner already rendered
