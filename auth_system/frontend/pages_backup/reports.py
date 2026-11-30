"""
pages/reports.py — Report generation page.
Requires ANALYST or ADMIN role.
"""

import streamlit as st
from oidc import require_page_role, is_authenticated, ensure_token_fresh
from api_client import ApiClient, ApiError

# ── Auth guard (must be first) ───────────────────────────────────────────────

require_page_role("ANALYST", "ADMIN", error_message="📋 Report generation requires the ANALYST or ADMIN role.")

if not ensure_token_fresh():
    st.warning("Session expired. Please sign in again.")
    st.rerun()

# ── Page ─────────────────────────────────────────────────────────────────────

st.title("📋 Report Generation")
st.caption("Generate data analysis reports.")
st.divider()

with st.form("report_form"):
    report_type = st.selectbox(
        "Report Type",
        ["sales_summary", "user_activity", "conversion_funnel", "retention_analysis"],
        format_func=lambda x: x.replace("_", " ").title(),
    )
    col1, col2 = st.columns(2)
    with col1:
        date_from = st.date_input("From Date")
    with col2:
        date_to = st.date_input("To Date")

    filters_raw = st.text_area(
        "Filters (JSON, optional)",
        value="{}",
        height=80,
    )

    submitted = st.form_submit_button("🚀 Generate Report", type="primary", use_container_width=True)

if submitted:
    import json

    try:
        filters = json.loads(filters_raw)
    except json.JSONDecodeError:
        st.error("Filters must be valid JSON.")
        st.stop()

    with st.spinner("Submitting report request…"):
        try:
            client = ApiClient()
            result = client.post(
                "/api/reports/generate",
                json={
                    "report_type": report_type,
                    "date_from": str(date_from),
                    "date_to": str(date_to),
                    "filters": filters,
                },
            )
            if result:
                st.success("✅ Report queued successfully!")
                st.json(result)
        except ApiError:
            pass  # Error banner already rendered by ApiClient
