import streamlit as st
from beavr_configs.cameras.defaults import DEFAULT_PROFILE


def render_streaming_config(selected_scene=None, hardware_mode: bool = False):
    """Render streaming and graphics settings in sidebar.

    Args:
        selected_scene: Selected scene (for simulation mode camera list)
        hardware_mode: Whether hardware mode is active
    """
    st.divider()
    st.subheader("🌐 Streaming & Graphics")

    if hardware_mode:
        # Hardware mode: stream from physical camera
        enable_streaming = st.toggle(
            "Enable Camera Streaming",
            value=False,
            help="Stream from physical camera via LiveKit",
        )
        use_viewer = False  # No sim viewer in hardware mode

        # Hardware camera settings
        camera_device = 0
        stream_camera = "hardware"
        physics_rate = 480  # Not used in hardware mode

        if enable_streaming:
            with st.expander("🔧 Camera Settings", expanded=False):
                camera_device = st.number_input(
                    "Camera Device",
                    value=0,
                    min_value=0,
                    max_value=10,
                    help="Camera device index (0 = default camera)",
                )
                col_res1, col_res2 = st.columns(2)
                with col_res1:
                    res_w = st.number_input("Width", value=DEFAULT_PROFILE.width, step=8)
                with col_res2:
                    res_h = st.number_input("Height", value=DEFAULT_PROFILE.height, step=8)

                stream_fps = st.number_input("Stream FPS", value=30, min_value=1, max_value=120)
                stream_bitrate = st.number_input(
                    "Bitrate (bps)", value=8_000_000, step=1_000_000, help="8 Mbps = 8,000,000"
                )
        else:
            res_w, res_h = DEFAULT_PROFILE.width, DEFAULT_PROFILE.height
            stream_fps = 30
            stream_bitrate = 8_000_000
    else:
        # Simulation mode: stream from sim camera
        enable_streaming = st.toggle(
            "Enable Video Streaming",
            value=True,
            help="Stream simulation video to web client using LiveKit",
        )
        camera_device = None

        if enable_streaming:
            st.info("💡 Headless Mode: Sim Viewer disabled while streaming.")
            use_viewer = False
        else:
            use_viewer = st.checkbox("Enable Sim Viewer", value=True)

        with st.expander("🔧 Advanced Stream & Sim Settings", expanded=False):
            # Dynamically populate camera list from scene if available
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
                help="Select Which camera to stream to LiveKit",
            )
            col_res1, col_res2 = st.columns(2)
            with col_res1:
                res_w = st.number_input("Width", value=DEFAULT_PROFILE.width, step=8)
            with col_res2:
                res_h = st.number_input("Height", value=DEFAULT_PROFILE.height, step=8)

            stream_fps = st.number_input("Stream FPS", value=30, min_value=1, max_value=120)
            stream_bitrate = st.number_input(
                "Bitrate (bps)", value=8_000_000, step=1_000_000, help="8 Mbps = 8,000,000"
            )
            physics_rate = st.number_input(
                "Physics Rate (Hz)", value=480, step=10, help="Should be a multiple of FPS (e.g. 480 for 60fps)"
            )

    return {
        "enable_streaming": enable_streaming,
        "use_viewer": use_viewer,
        "stream_camera": stream_camera if not hardware_mode else "hardware",
        "stream_resolution": (res_w, res_h),
        "stream_fps": stream_fps,
        "stream_bitrate": stream_bitrate,
        "physics_rate": physics_rate if not hardware_mode else 480,
        "camera_device": camera_device,
    }
