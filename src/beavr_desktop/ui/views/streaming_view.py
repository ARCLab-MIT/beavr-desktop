import time
from dataclasses import dataclass
from urllib.parse import urlparse

import streamlit as st

from beavr_desktop.session.orchestrator import SessionState
from beavr_desktop.ui.components.keyboard_panel import get_broadcaster_from_session, render_keyboard_panel


@dataclass(frozen=True)
class SimCameraStreamStatus:
    stream_id: str
    label: str
    device: str
    http_port: int
    stream_host: str | None = None
    running: bool = True
    last_error: str | None = None

    @property
    def stream_url(self) -> str:
        return _stream_url_for_port(self.http_port, self.stream_host)


def _normalize_stream_host(stream_host: str | None) -> str:
    if not stream_host:
        return "localhost"

    host = stream_host.strip()
    if "://" in host:
        parsed = urlparse(host)
        host = parsed.hostname or host
    else:
        host = host.split(":", 1)[0]

    if host in {"", "0.0.0.0", "127.0.0.1"}:
        return "localhost"
    return host


def _stream_url_for_port(http_port: int, stream_host: str | None = None) -> str:
    host = _normalize_stream_host(stream_host)
    return f"http://{host}:{int(http_port)}"


def _resolve_hardware_camera_streams(
    statuses: list, stream_host: str | None = None
) -> list[SimCameraStreamStatus]:
    return [
        SimCameraStreamStatus(
            stream_id=status.stream_id,
            label=status.label,
            device=str(status.device),
            http_port=int(status.http_port),
            stream_host=stream_host,
            running=status.running,
            last_error=status.last_error,
        )
        for status in statuses
    ]


def _stream_session_key(stream_id: str) -> int:
    key_name = f"_stream_session_key_{stream_id}"
    session_key = st.session_state.get(key_name)
    if session_key is None:
        session_key = int(time.time() * 1000)
        st.session_state[key_name] = session_key
    return session_key


def _clear_stream_session_keys() -> None:
    for key in list(st.session_state):
        if key.startswith("_stream_session_key"):
            st.session_state.pop(key, None)


def _render_camera_tile(stream, frame_height: int) -> None:
    st.caption(f"{stream.label} · {stream.device}")
    if not stream.running:
        st.warning(stream.last_error or "Camera stream is not running.")
        return

    session_key = _stream_session_key(stream.stream_id)
    stream_url = f"{stream.stream_url}?session={session_key}"
    st.components.v1.iframe(stream_url, height=frame_height, scrolling=True)


def _shift_camera_window(window_key: str, start_index: int, max_start: int, delta: int) -> None:
    st.session_state[window_key] = min(max(0, start_index + delta), max_start)


def _render_camera_carousel(
    title: str,
    streams: list,
    *,
    window_key: str,
    prev_key: str,
    next_key: str,
    frame_height: int,
) -> None:
    if not streams:
        return

    st.divider()
    st.subheader(title)
    visible_count = min(2, len(streams))
    max_start = max(0, len(streams) - visible_count)
    start_index = min(st.session_state.get(window_key, 0), max_start)

    visible_streams = streams[start_index : start_index + visible_count]
    with st.container(border=True):
        if max_start > 0:
            st.caption(f"{start_index + 1}-{start_index + len(visible_streams)} / {len(streams)}")

        left_col, camera_col, right_col = st.columns([1, 14, 1])
        with left_col:
            st.button(
                "<",
                disabled=start_index == 0,
                key=prev_key,
                use_container_width=True,
                on_click=_shift_camera_window,
                args=(window_key, start_index, max_start, -1),
            )

        with camera_col:
            camera_columns = st.columns(visible_count)
            for col, stream in zip(camera_columns, visible_streams, strict=False):
                with col:
                    _render_camera_tile(stream, frame_height)

        with right_col:
            st.button(
                ">",
                disabled=start_index >= max_start,
                key=next_key,
                use_container_width=True,
                on_click=_shift_camera_window,
                args=(window_key, start_index, max_start, 1),
            )


def _scene_camera_names(scene) -> list[str]:
    if not scene:
        return []

    try:
        from beavr_configs.sim.scenes import load_scene_yaml

        scene_data = load_scene_yaml(str(scene))
        return [camera["name"] for camera in scene_data.get("cameras", []) if camera.get("name")]
    except Exception:
        return []


def _resolve_sim_camera_streams(status) -> list[SimCameraStreamStatus]:
    info = status.info
    if info is None:
        return []

    streaming_enabled = getattr(
        info,
        "streaming_enabled",
        st.session_state.get("sim_streaming_enabled", True),
    )
    if not streaming_enabled:
        return []

    cameras = getattr(info, "stream_cameras", None)
    if cameras is None:
        cameras = st.session_state.get("sim_stream_cameras")
    camera_names = list(cameras or [])
    if not camera_names:
        camera_names = _scene_camera_names(getattr(info, "scene", None))
    if not camera_names:
        return []

    stream_port_value = getattr(info, "stream_port", None) or st.session_state.get("sim_stream_port") or 8080
    stream_port = int(stream_port_value)
    stream_host = getattr(info, "stream_host", None) or st.session_state.get("sim_stream_host")
    configured_ports = getattr(info, "stream_ports", None)
    if configured_ports is None:
        configured_ports = st.session_state.get("sim_stream_ports")
    ports = list(configured_ports or [])
    if configured_ports and len(ports) != len(camera_names):
        return []
    if not ports:
        ports = [stream_port + index for index in range(len(camera_names))]

    return [
        SimCameraStreamStatus(
            stream_id=f"sim-{camera_name}-{port}",
            label=camera_name,
            device=f":{port}",
            http_port=int(port),
            stream_host=stream_host,
        )
        for camera_name, port in zip(camera_names, ports, strict=True)
    ]


def render_streaming_view(orchestrator, status, hardware_mode: bool = False):
    """Render camera stream (sim or hardware) and keyboard panel."""
    if hardware_mode:
        statuses = orchestrator.hardware_camera_stream_statuses()
        if statuses and not st.session_state.get("recording_session_active"):
            stream_host = st.session_state.get("hardware_stream_host")
            _render_camera_carousel(
                "📺 Hardware Cameras",
                _resolve_hardware_camera_streams(statuses, stream_host),
                window_key="hardware_camera_start_index",
                prev_key="hardware_camera_prev",
                next_key="hardware_camera_next",
                frame_height=360,
            )
        elif status.state != SessionState.RUNNING:
            return

    elif status.state != SessionState.RUNNING:
        # Clear stream session key when not running (so new key is generated for next session)
        _clear_stream_session_keys()
        return

    if not hardware_mode and not st.session_state.get("recording_session_active"):
        _render_camera_carousel(
            "📺 Simulation Cameras",
            _resolve_sim_camera_streams(status),
            window_key="sim_camera_start_index",
            prev_key="sim_camera_prev",
            next_key="sim_camera_next",
            frame_height=360,
        )

    if st.session_state.get("session_mobile_robot"):
        st.divider()
        broadcaster = get_broadcaster_from_session()
        render_keyboard_panel(broadcaster=broadcaster)
