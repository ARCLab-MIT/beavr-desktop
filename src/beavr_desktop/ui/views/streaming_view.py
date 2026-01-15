import streamlit as st

from beavr_desktop.session.orchestrator import SessionState
from beavr_desktop.ui.components.keyboard_panel import get_broadcaster_from_session, render_keyboard_panel


def render_streaming_view(orchestrator, status):
    """Render simulation camera stream and keyboard panel."""
    if status.state == SessionState.RUNNING and not st.session_state.get("recording_session_active"):
        st.divider()
        st.subheader("📺 Simulation Camera")
        stream_url = "http://localhost:8080"
        st.components.v1.iframe(stream_url, height=500, scrolling=True)

        if st.session_state.get("session_mobile_robot"):
            st.divider()
            broadcaster = get_broadcaster_from_session()
            render_keyboard_panel(broadcaster=broadcaster)
