import streamlit as st
from beavr_configs.cameras.defaults import DEFAULT_PROFILE

from beavr_desktop.session.hardware_streams import HardwareCameraStreamSpec
from beavr_desktop.ui.views.streaming_view import _stream_url_for_port


@st.cache_data(ttl=30)  # Cache for 30 seconds to avoid repeated detection
def _detect_cameras() -> list[dict]:
    """Detect available external cameras (excludes built-in webcams)."""
    try:
        from beavr_teleop.teleop.cameras.camera_opencv import OpenCVCamera

        return OpenCVCamera.find_cameras(include_builtin=False)
    except Exception:
        return []


def _render_common_stream_settings():
    """Render common streaming settings (shared between sim and hardware modes)."""
    col_res1, col_res2 = st.columns(2)
    with col_res1:
        res_w = st.number_input("Width", value=DEFAULT_PROFILE.width, step=8)
    with col_res2:
        res_h = st.number_input("Height", value=DEFAULT_PROFILE.height, step=8)

    stream_fps = st.number_input("Stream FPS", value=30, min_value=1, max_value=120)
    stream_bitrate = st.number_input(
        "Bitrate (bps)", value=8_000_000, step=1_000_000, help="8 Mbps = 8,000,000"
    )
    return res_w, res_h, stream_fps, stream_bitrate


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
    return options[:1]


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
    stream_camera = "hardware" if hardware_mode else "overhead"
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
                use_manual = st.session_state.get("use_manual_camera", not cameras)

                if not cameras:
                    st.warning("No external cameras detected. Using manual device index.")

                if cameras and not use_manual:
                    camera_options = {f"{cam['name']} ({cam['id']})": cam for cam in cameras}
                    previous_ids = set(st.session_state.get("selected_camera_ids", []))
                    default_labels = [
                        label for label, cam in camera_options.items() if cam["id"] in previous_ids
                    ]
                    if not default_labels and camera_options:
                        default_labels = [next(iter(camera_options))]

                    selected_labels = _render_camera_multiselect(
                        "Cameras",
                        list(camera_options.keys()),
                        default_labels,
                        "Detected external cameras (metadata-only V4L2 nodes filtered)",
                    )
                    selected_camera_infos = [camera_options[label] for label in selected_labels]
                    selected_camera_ids = [cam["id"] for cam in selected_camera_infos]
                    st.session_state.selected_camera_ids = selected_camera_ids
                    camera_device = selected_camera_ids[0] if selected_camera_ids else None
                else:
                    camera_device = 0

                # Manual fallback
                use_manual = st.checkbox(
                    "Use manual device index",
                    value=st.session_state.get("use_manual_camera", not cameras),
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

                stream_camera = stream_cameras[0]

            # Common streaming settings
            res_w, res_h, stream_fps, stream_bitrate = _render_common_stream_settings()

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
