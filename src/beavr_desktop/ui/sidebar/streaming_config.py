import streamlit as st
from beavr_configs.cameras.defaults import DEFAULT_PROFILE

from beavr_desktop.session.cameras import (
    CAMERA_TYPE_REALSENSE,
    MODALITY_DEPTH,
    discover_hardware_cameras,
)
from beavr_desktop.session.hardware_streams import HardwareCameraStreamSpec
from beavr_desktop.ui.views.streaming_view import _stream_url_for_port

_NO_SECONDARY_CAMERA = "__no_secondary_camera__"


@st.cache_data(show_spinner=False)
def _detect_cameras() -> list[dict]:
    """Detect available external cameras (excludes built-in webcams)."""
    return discover_hardware_cameras(include_builtin=False)


def _camera_option_base_label(camera: dict) -> str:
    camera_type = str(camera.get("camera_type") or camera.get("type") or "camera").lower()
    modalities = tuple(camera.get("modalities") or ())
    modality_text = "RGB + depth" if MODALITY_DEPTH in modalities else "RGB"
    type_text = "RealSense" if camera_type == CAMERA_TYPE_REALSENSE else camera_type.upper()
    return f"{camera['name']} ({type_text}, {modality_text})"


def _camera_options(cameras: list[dict]) -> dict[str, dict]:
    """Build stable, compact labels without exposing raw device ids."""
    base_counts: dict[str, int] = {}
    for camera in cameras:
        label = _camera_option_base_label(camera)
        base_counts[label] = base_counts.get(label, 0) + 1

    seen: dict[str, int] = {}
    options: dict[str, dict] = {}
    for camera in cameras:
        label = _camera_option_base_label(camera)
        if base_counts[label] > 1:
            seen[label] = seen.get(label, 0) + 1
            label = f"{label} #{seen[label]}"
        options[label] = camera
    return options


def _camera_id(camera: dict) -> int | str:
    return camera["id"]


def _camera_supports_depth(camera: dict) -> bool:
    return MODALITY_DEPTH in tuple(camera.get("modalities") or ())


def _prioritized_camera_ids(cameras: list[dict]) -> list[int | str]:
    """Depth-capable cameras first, then stable discovery order."""
    indexed = list(enumerate(cameras))
    indexed.sort(
        key=lambda item: (
            0 if _camera_supports_depth(item[1]) else 1,
            item[0],
        )
    )
    return [_camera_id(camera) for _, camera in indexed]


def _hardware_camera_role_defaults(
    cameras: list[dict],
    *,
    previous_primary_id: int | str | None = None,
    previous_secondary_id: int | str | None = None,
    previous_extra_ids: list[int | str] | None = None,
) -> tuple[int | str | None, int | str | None, list[int | str]]:
    """Pick primary/secondary/extras with depth cameras first and all feeds selected."""
    prioritized_ids = _prioritized_camera_ids(cameras)
    available_ids = set(prioritized_ids)
    if not prioritized_ids:
        return None, None, []

    primary_id = previous_primary_id if previous_primary_id in available_ids else prioritized_ids[0]

    secondary_candidates = [camera_id for camera_id in prioritized_ids if camera_id != primary_id]
    secondary_id = (
        previous_secondary_id
        if previous_secondary_id in secondary_candidates
        else (secondary_candidates[0] if secondary_candidates else None)
    )

    assigned_ids = {camera_id for camera_id in (primary_id, secondary_id) if camera_id is not None}
    extra_ids: list[int | str] = []
    for camera_id in previous_extra_ids or []:
        if camera_id in available_ids and camera_id not in assigned_ids and camera_id not in extra_ids:
            extra_ids.append(camera_id)

    for camera_id in prioritized_ids:
        if camera_id not in assigned_ids and camera_id not in extra_ids:
            extra_ids.append(camera_id)

    return primary_id, secondary_id, extra_ids


def _render_hardware_camera_selectors(cameras: list[dict]) -> list[dict]:
    """Render ordered primary/secondary/extra camera controls."""
    if not cameras:
        st.warning("No external cameras detected. Enable manual device index to stream one.")
        return []

    camera_options = _camera_options(cameras)
    camera_by_id = {camera["id"]: camera for camera in cameras}
    label_by_id = {camera["id"]: label for label, camera in camera_options.items()}
    prioritized_ids = _prioritized_camera_ids(cameras)
    camera_signature = tuple(prioritized_ids)

    if st.session_state.get("hardware_camera_selection_signature") != camera_signature:
        primary_id, secondary_id, extra_ids = _hardware_camera_role_defaults(
            cameras,
            previous_primary_id=st.session_state.get("hardware_primary_camera_id"),
            previous_secondary_id=st.session_state.get("hardware_secondary_camera_id"),
            previous_extra_ids=st.session_state.get("hardware_extra_camera_ids", []),
        )
        st.session_state["hardware_primary_camera_id"] = primary_id
        st.session_state["hardware_secondary_camera_id"] = (
            secondary_id if secondary_id is not None else _NO_SECONDARY_CAMERA
        )
        st.session_state["hardware_extra_camera_ids"] = extra_ids
        st.session_state["hardware_camera_selection_signature"] = camera_signature

    if st.session_state.get("hardware_primary_camera_id") not in prioritized_ids:
        st.session_state["hardware_primary_camera_id"] = prioritized_ids[0]

    primary_id = st.selectbox(
        "Primary camera",
        options=prioritized_ids,
        format_func=lambda camera_id: label_by_id.get(camera_id, str(camera_id)),
        key="hardware_primary_camera_id",
        help="First feed forwarded to the headset/web client. Depth-capable cameras are selected first by default.",
    )

    secondary_options = [camera_id for camera_id in prioritized_ids if camera_id != primary_id]
    secondary_widget_options = [_NO_SECONDARY_CAMERA, *secondary_options]
    if st.session_state.get("hardware_secondary_camera_id") not in secondary_widget_options:
        st.session_state["hardware_secondary_camera_id"] = (
            secondary_options[0] if secondary_options else _NO_SECONDARY_CAMERA
        )

    secondary_selection = st.selectbox(
        "Secondary camera",
        options=secondary_widget_options,
        format_func=lambda camera_id: (
            "None" if camera_id == _NO_SECONDARY_CAMERA else label_by_id.get(camera_id, str(camera_id))
        ),
        key="hardware_secondary_camera_id",
        help="Optional second headset/web feed. Leave empty when only one camera is connected.",
    )
    secondary_id = None if secondary_selection == _NO_SECONDARY_CAMERA else secondary_selection

    blocked_ids = {camera_id for camera_id in (primary_id, secondary_id) if camera_id is not None}
    extra_options = [camera_id for camera_id in prioritized_ids if camera_id not in blocked_ids]
    st.session_state["hardware_extra_camera_ids"] = [
        camera_id
        for camera_id in st.session_state.get("hardware_extra_camera_ids", [])
        if camera_id in extra_options
    ]
    extra_ids = st.multiselect(
        "Extra cameras",
        options=extra_options,
        format_func=lambda camera_id: label_by_id.get(camera_id, str(camera_id)),
        key="hardware_extra_camera_ids",
        help="Additional streams recorded and exposed after the primary and secondary feeds.",
    )

    selected_ids = [primary_id]
    if secondary_id is not None:
        selected_ids.append(secondary_id)
    selected_ids.extend(extra_ids)

    st.session_state.selected_camera_ids = selected_ids
    return [camera_by_id[camera_id] for camera_id in selected_ids if camera_id in camera_by_id]


def _render_common_stream_settings(
    *,
    default_width: int | None = None,
    default_height: int | None = None,
    default_fps: int = 30,
    default_bitrate: int = 8_000_000,
):
    """Render common streaming settings (shared between sim and hardware modes)."""
    col_res1, col_res2 = st.columns(2)
    with col_res1:
        res_w = st.number_input("Width", value=default_width or DEFAULT_PROFILE.width, step=8)
    with col_res2:
        res_h = st.number_input("Height", value=default_height or DEFAULT_PROFILE.height, step=8)

    stream_fps = st.number_input("Stream FPS", value=default_fps, min_value=1, max_value=120)
    stream_bitrate = st.number_input(
        "Bitrate (bps)", value=default_bitrate, step=1_000_000, help="8 Mbps = 8,000,000"
    )
    return res_w, res_h, stream_fps, stream_bitrate


def _hardware_stream_defaults(cameras: list[dict]) -> tuple[int | None, int | None, int, int]:
    for camera in cameras:
        resolution = camera.get("stream_resolution")
        if resolution:
            return int(resolution[0]), int(resolution[1]), int(camera.get("stream_fps") or 30), 8_000_000
    return None, None, 30, 8_000_000


def _render_camera_multiselect(
    label: str,
    options: list[str],
    default: list[str],
    help_text: str,
) -> list[str]:
    """Render a shared multi-camera selector for hardware and simulation modes."""
    selected = st.multiselect(
        label,
        options=options,
        default=default,
        help=help_text,
    )
    if selected:
        return selected

    st.warning("Select at least one camera to stream.")
    return []


def _render_hardware_stream_controls(orchestrator, stream_specs, livekit_node_ip: str | None) -> None:
    """Render backend camera stream preflight controls."""
    if orchestrator is None:
        return

    statuses = orchestrator.hardware_camera_stream_statuses()
    col_start, col_stop = st.columns(2)
    with col_start:
        if st.button(
            "Start Camera Streams",
            disabled=not stream_specs,
            use_container_width=True,
            key="start_camera_streams",
        ):
            ok, msg = orchestrator.start_hardware_camera_streams(
                stream_specs,
                livekit_node_ip=livekit_node_ip,
            )
            if ok:
                st.info(msg)
                st.session_state["hardware_mode"] = True
                st.session_state["hardware_stream_host"] = livekit_node_ip
            else:
                st.warning(msg)
            st.rerun()

    with col_stop:
        if st.button(
            "Stop Camera Streams",
            disabled=not statuses,
            use_container_width=True,
            key="stop_camera_streams",
        ):
            orchestrator.stop_hardware_camera_streaming()
            st.session_state["stream_resolution"] = None
            st.session_state.pop("hardware_stream_host", None)
            st.rerun()

    for status in statuses:
        if status.running:
            drop_text = f", {status.drop_count} drops" if status.drop_count else ""
            stream_url = _stream_url_for_port(status.http_port, livekit_node_ip)
            st.markdown(f"{status.label}: :green[{stream_url}] ({status.fps:.1f} fps{drop_text})")
        else:
            detail = status.last_error or "not running"
            st.markdown(f"{status.label}: :red[{detail}]")


def render_streaming_config(
    selected_scene=None,
    hardware_mode: bool = False,
    orchestrator=None,
    livekit_node_ip: str | None = None,
):
    """Render streaming and graphics settings in sidebar.

    Args:
        selected_scene: Selected scene (for simulation mode camera list)
        hardware_mode: Whether hardware mode is active
    """
    st.divider()
    st.subheader("🌐 Streaming & Graphics")

    # Streaming toggle - label differs by mode
    toggle_label = "Enable Camera Streaming" if hardware_mode else "Enable Video Streaming"
    toggle_help = (
        "Stream from physical camera via LiveKit"
        if hardware_mode
        else "Stream simulation video to web client using LiveKit"
    )
    enable_streaming = st.toggle(toggle_label, value=True, help=toggle_help)

    # Mode-specific defaults
    camera_device = None
    camera_streams: list[HardwareCameraStreamSpec] = []
    stream_camera: str | None = None
    stream_cameras: list[str] | None = None
    physics_rate = 480
    use_viewer = False
    selected_camera_infos: list[dict] = []
    use_manual = False

    # Sim-only: viewer toggle when streaming disabled
    if not hardware_mode:
        if enable_streaming:
            st.info("💡 Headless Mode: Sim Viewer disabled while streaming.")
        else:
            use_viewer = st.checkbox("Enable Sim Viewer", value=True)

    # Settings expander (shown when streaming enabled, or always for sim advanced settings)
    if enable_streaming or not hardware_mode:
        expander_label = "🔧 Camera Settings" if hardware_mode else "🔧 Advanced Stream & Sim Settings"
        with st.expander(expander_label, expanded=False):
            # Hardware-only: camera device selector
            if hardware_mode:
                # Camera detection with refresh button
                if st.button("🔄 Refresh Camera List", help="Re-detect available cameras"):
                    _detect_cameras.clear()
                    st.rerun()

                cameras = _detect_cameras()
                use_manual = st.session_state.get("use_manual_camera", False)

                if not cameras:
                    st.warning("No external cameras detected. Enable manual device index to stream one.")

                if cameras and not use_manual:
                    selected_camera_infos = _render_hardware_camera_selectors(cameras)
                    selected_camera_ids = [_camera_id(camera) for camera in selected_camera_infos]
                    camera_device = selected_camera_ids[0] if selected_camera_ids else None
                else:
                    camera_device = 0

                # Manual override
                use_manual = st.checkbox(
                    "Use manual device index",
                    value=st.session_state.get("use_manual_camera", False),
                )
                st.session_state.use_manual_camera = use_manual

                if use_manual:
                    camera_device = st.number_input(
                        "Device Index",
                        value=st.session_state.get("manual_camera_index", 0),
                        min_value=0,
                        max_value=60,
                        help="Enter device index manually (e.g., 0, 1, 2)",
                    )
                    st.session_state.manual_camera_index = camera_device
                    st.session_state.selected_camera_ids = [camera_device]

            # Sim-only: camera name selector from scene
            if not hardware_mode:
                camera_options = ["overhead"]
                if selected_scene:
                    try:
                        from beavr_configs.sim.scenes import load_scene_yaml

                        scene_data = load_scene_yaml(str(selected_scene))
                        if "cameras" in scene_data:
                            camera_options = [cam["name"] for cam in scene_data["cameras"]]
                    except Exception as e:
                        st.warning(f"Could not load cameras from scene: {e}")

                stream_cameras = _render_camera_multiselect(
                    "Stream Cameras",
                    camera_options,
                    camera_options,
                    "Start one LiveKit stream per selected camera on 8080, 8081, ...",
                )

                stream_camera = stream_cameras[0] if stream_cameras else None

            # Common streaming settings
            if hardware_mode:
                default_w, default_h, default_fps, default_bitrate = _hardware_stream_defaults(
                    selected_camera_infos
                )
            else:
                default_w, default_h, default_fps, default_bitrate = None, None, 30, 8_000_000
            res_w, res_h, stream_fps, stream_bitrate = _render_common_stream_settings(
                default_width=default_w,
                default_height=default_h,
                default_fps=default_fps,
                default_bitrate=default_bitrate,
            )

            if hardware_mode:
                resolution = (int(res_w), int(res_h))
                fps = int(stream_fps)
                bitrate = int(stream_bitrate)
                if use_manual and camera_device is not None:
                    camera_streams = [
                        HardwareCameraStreamSpec.manual(
                            camera_device,
                            resolution=resolution,
                            fps=fps,
                            bitrate=bitrate,
                        )
                    ]
                else:
                    camera_streams = [
                        HardwareCameraStreamSpec.from_camera_info(
                            camera,
                            index=index,
                            resolution=resolution,
                            fps=fps,
                            bitrate=bitrate,
                        )
                        for index, camera in enumerate(selected_camera_infos)
                    ]

                _render_hardware_stream_controls(orchestrator, camera_streams, livekit_node_ip)

            # Sim-only: physics rate
            if not hardware_mode:
                physics_rate = st.number_input(
                    "Physics Rate (Hz)",
                    value=480,
                    step=10,
                    help="Should be a multiple of FPS (e.g. 480 for 60fps)",
                )
    else:
        # Defaults when expander not shown
        res_w, res_h = DEFAULT_PROFILE.width, DEFAULT_PROFILE.height
        stream_fps = 30
        stream_bitrate = 8_000_000

    return {
        "enable_streaming": enable_streaming,
        "use_viewer": use_viewer,
        "stream_camera": stream_camera,
        "stream_cameras": stream_cameras,
        "stream_port": 8080,
        "stream_ports": None,
        "stream_resolution": (res_w, res_h),
        "stream_fps": stream_fps,
        "stream_bitrate": stream_bitrate,
        "physics_rate": physics_rate,
        "camera_device": camera_device,
        "camera_streams": camera_streams,
    }
