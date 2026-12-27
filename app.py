from __future__ import annotations

import streamlit as st

from views.compare import render_compare_view
from views.measured import render_measured_view
from views.runs import render_runs_view
from views.state import (
    get_app_mode,
    init_session_state,
    request_widget_sync,
    start_guided_tour,
)
from views.tolerance import render_tolerance_view

st.set_page_config(
    page_title="Robot Link Lab | Packet loss and robot motion",
    page_icon=":material/precision_manufacturing:",
    layout="wide",
)

try:
    app_mode = get_app_mode()
except ValueError as exc:
    st.error(str(exc), title="Configuration error")
    st.stop()

init_session_state()

NAV_OPTIONS: tuple[str, ...] = ("Compare", "Tolerance", "Measured delay", "Saved runs")

with st.container(horizontal=True, vertical_alignment="center"):
    st.markdown(":material/precision_manufacturing: **Robot Link Lab**")
    chosen_view = st.segmented_control(
        "Navigation",
        options=list(NAV_OPTIONS),
        required=True,
        label_visibility="collapsed",
        wrap=True,
        key="nav_view_control",
    )
    if chosen_view is not None and chosen_view != st.session_state["nav_view"]:
        # Streamlit discards widget keys when their view is no longer rendered.
        # Restore the saved settings before mounting the comparison controls again.
        st.session_state["nav_view"] = chosen_view
        st.session_state["playing"] = False
        st.session_state["play_start_ns"] = None
        if chosen_view == "Compare":
            request_widget_sync()
        st.rerun()

    if st.button(
        "Guided tour",
        key="top_guided_tour_btn",
        icon=":material/school:",
        size="medium",
    ):
        start_guided_tour()
        st.rerun()

    if app_mode == "local":
        st.badge("Local mode (SQLite)", icon=":material/database:", color="blue")
    else:
        st.badge("Public demo (session only)", icon=":material/public:", color="gray")

current_view = str(st.session_state["nav_view"])
if current_view == "Compare":
    render_compare_view(app_mode)
elif current_view == "Saved runs":
    render_runs_view(app_mode)
elif current_view == "Tolerance":
    render_tolerance_view()
else:
    render_measured_view()
