import streamlit as st
from beavr_configs.cameras.defaults import DEFAULT_PROFILE


def render_streaming_config(selected_scene=None):
    """Render streaming and graphics settings in sidebar."""
    st.divider()
    st.subheader("🌐 Streaming & Graphics")

    enable_streaming = st.toggle(
        "Enable Video Streaming",
        value=True,
        help="Stream simulation video to web client using LiveKit",
    )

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
        "stream_camera": stream_camera,
        "stream_resolution": (res_w, res_h),
        "stream_fps": stream_fps,
        "stream_bitrate": stream_bitrate,
        "physics_rate": physics_rate,
    }
