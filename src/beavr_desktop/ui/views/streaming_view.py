import time

import streamlit as st

from beavr_desktop.session.orchestrator import SessionState
from beavr_desktop.ui.components.keyboard_panel import get_broadcaster_from_session, render_keyboard_panel


def render_streaming_view(orchestrator, status):
    """Render camera stream (sim or hardware) and keyboard panel."""
    # Clear stream session key when not running (so new key is generated for next session)
    if status.state != SessionState.RUNNING:
        st.session_state.pop("_stream_session_key", None)
        return

    if not st.session_state.get("recording_session_active"):
        st.divider()
        hardware_mode = st.session_state.get("hardware_mode", False)
        title = "Hardware Camera" if hardware_mode else "Simulation Camera"
        st.subheader(f"📺 {title}")

        # Generate unique session key to force iframe refresh on new sessions
        # This prevents the web client from trying to reconnect to stale rooms
        session_key = st.session_state.get("_stream_session_key")
        if session_key is None:
            session_key = int(time.time() * 1000)
            st.session_state["_stream_session_key"] = session_key

        stream_url = f"http://localhost:8080?session={session_key}"
        st.components.v1.iframe(stream_url, height=500, scrolling=True)

    if st.session_state.get("session_mobile_robot"):
        st.divider()
        broadcaster = get_broadcaster_from_session()
        render_keyboard_panel(broadcaster=broadcaster)
