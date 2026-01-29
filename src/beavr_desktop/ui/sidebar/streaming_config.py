import streamlit as st
from beavr_configs.cameras.defaults import DEFAULT_PROFILE


@st.cache_data(ttl=30)  # Cache for 30 seconds to avoid repeated detection
def _detect_cameras() -> list[dict]:
    """Detect available external cameras (excludes built-in webcams)."""
    try:
        from beavr_teleop.teleop.cameras import OpenCVCamera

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


def render_streaming_config(selected_scene=None, hardware_mode: bool = False):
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
    stream_camera = "hardware" if hardware_mode else "overhead"
    physics_rate = 480
    use_viewer = False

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
                # Refresh button to re-detect cameras
                cam_col1, cam_col2 = st.columns([3, 1])
                with cam_col2:
                    if st.button("🔄", help="Re-detect cameras"):
                        _detect_cameras.clear()
                        st.rerun()

                cameras = _detect_cameras()
                use_manual = st.session_state.get("use_manual_camera", not cameras)

                with cam_col1:
                    if not cameras and not use_manual:
                        st.warning("No external cameras detected")

                if cameras:
                    # Build options: "Name (device_id)"
                    camera_options = {f"{cam['name']} ({cam['id']})": cam["id"] for cam in cameras}

                    # Try to restore previous selection by camera ID
                    default_index = 0
                    prev_camera_id = st.session_state.get("selected_camera_id")
                    if prev_camera_id is not None:
                        for idx, (label, cam_id) in enumerate(camera_options.items()):
                            if cam_id == prev_camera_id:
                                default_index = idx
                                break

                    selected = st.selectbox(
                        "Camera",
                        options=list(camera_options.keys()),
                        index=default_index,
                        help="Detected external cameras (built-in webcams filtered)",
                    )
                    camera_device = camera_options[selected]
                    st.session_state.selected_camera_id = camera_device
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
                        help="Enter device index manually (e.g., 0, 2, 3)",
                    )
                    st.session_state.manual_camera_index = camera_device
                    st.session_state.selected_camera_id = camera_device

                # Live camera preview using WebRTC for smooth video
                if camera_device is not None:
                    preview_on = st.toggle(
                        "📹 Live Preview",
                        value=st.session_state.get("camera_preview_on", False),
                        key="camera_preview_toggle",
                    )
                    st.session_state.camera_preview_on = preview_on

                    if preview_on:
                        try:
                            from streamlit_webrtc import webrtc_streamer

                            # Hide the STOP button with CSS
                            st.markdown(
                                """<style>
                                .stWebrtcStreamer button { display: none !important; }
                                .stWebrtcStreamer video { max-height: 200px; object-fit: contain; }
                                </style>""",
                                unsafe_allow_html=True,
                            )

                            webrtc_streamer(
                                key=f"camera_preview_{camera_device}",
                                rtc_configuration={"iceServers": [{"urls": ["stun:stun.l.google.com:19302"]}]},
                                media_stream_constraints={
                                    "video": {
                                        "deviceId": str(camera_device),
                                        "width": {"ideal": 320},
                                        "height": {"ideal": 240},
                                    },
                                    "audio": False,
                                },
                                desired_playing_state=True,
                                video_html_attrs={
                                    "autoPlay": True,
                                    "muted": True,
                                    "style": {"width": "100%", "max-height": "200px"},
                                },
                            )
                        except ImportError:
                            st.warning("streamlit-webrtc not installed.")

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

                stream_camera = st.selectbox(
                    "Stream Camera",
                    options=camera_options,
                    index=0,
                    help="Select which camera to stream to LiveKit",
                )

            # Common streaming settings
            res_w, res_h, stream_fps, stream_bitrate = _render_common_stream_settings()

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
        "stream_resolution": (res_w, res_h),
        "stream_fps": stream_fps,
        "stream_bitrate": stream_bitrate,
        "physics_rate": physics_rate,
        "camera_device": camera_device,
    }
