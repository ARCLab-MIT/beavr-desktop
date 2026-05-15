import time

import streamlit as st

from beavr_desktop.session.orchestrator import SessionState
from beavr_desktop.ui.components.keyboard_panel import get_broadcaster_from_session, render_keyboard_panel


def _stream_session_key(stream_id: str) -> int:
    key_name = f"_stream_session_key_{stream_id}"
    session_key = st.session_state.get(key_name)
    if session_key is None:
        session_key = int(time.time() * 1000)
        st.session_state[key_name] = session_key
    return session_key


def _render_hardware_camera_tile(stream, frame_height: int) -> None:
    st.caption(f"{stream.label} · {stream.device}")
    if not stream.running:
        st.warning(stream.last_error or "Camera stream is not running.")
        return

    session_key = _stream_session_key(stream.stream_id)
    stream_url = f"{stream.stream_url}?session={session_key}"
    st.components.v1.iframe(stream_url, height=frame_height, scrolling=True)


def _shift_hardware_camera_window(start_index: int, max_start: int, delta: int) -> None:
    st.session_state["hardware_camera_start_index"] = min(max(0, start_index + delta), max_start)
    st.rerun()


def render_streaming_view(orchestrator, status, hardware_mode: bool = False):
    """Render camera stream (sim or hardware) and keyboard panel."""
    if hardware_mode:
        statuses = orchestrator.hardware_camera_stream_statuses()
        if statuses and not st.session_state.get("recording_session_active"):
            st.divider()
            st.subheader("📺 Hardware Cameras")
            visible_count = min(2, len(statuses))
            max_start = max(0, len(statuses) - visible_count)
            start_index = min(st.session_state.get("hardware_camera_start_index", 0), max_start)
            frame_height = 360

            visible_streams = statuses[start_index : start_index + visible_count]
            with st.container(border=True):
                if max_start > 0:
                    st.caption(f"{start_index + 1}-{start_index + len(visible_streams)} / {len(statuses)}")

                left_col, camera_col, right_col = st.columns([1, 14, 1])
                with left_col:
                    if st.button(
                        "<",
                        disabled=start_index == 0,
                        key="hardware_camera_prev",
                        use_container_width=True,
                    ):
                        _shift_hardware_camera_window(start_index, max_start, -1)

                with camera_col:
                    camera_columns = st.columns(visible_count)
                    for col, stream in zip(camera_columns, visible_streams, strict=False):
                        with col:
                            _render_hardware_camera_tile(stream, frame_height)

                with right_col:
                    if st.button(
                        ">",
                        disabled=start_index >= max_start,
                        key="hardware_camera_next",
                        use_container_width=True,
                    ):
                        _shift_hardware_camera_window(start_index, max_start, 1)
        elif status.state != SessionState.RUNNING:
            return

    elif status.state != SessionState.RUNNING:
        # Clear stream session key when not running (so new key is generated for next session)
        st.session_state.pop("_stream_session_key", None)
        return

    if not hardware_mode and not st.session_state.get("recording_session_active"):
        st.divider()
        st.subheader("📺 Simulation Camera")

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
