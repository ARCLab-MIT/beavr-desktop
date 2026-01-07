"""BEAVR Control Center - Main Streamlit Application.

Provides a GUI for:
- Selecting robot combinations
- Starting/stopping teleop sessions
- Monitoring session status
"""

from datetime import datetime

import streamlit as st
from beavr_configs.core.enums import HandSide
from beavr_configs.sim.schemas import SimServerConfig
from beavr_configs.teleop.protocol import DEFAULT_HOST_ADDRESS
from beavr_configs.teleop.schemas import TeleopClientConfig
from beavr_sim.scenes import (
    get_composed_robot_by_name,
    list_composed_robots,
)

from beavr_desktop.config.connections.check_connection import check_vr_connection
from beavr_desktop.session.manager import ProcessManager
from beavr_desktop.session.orchestrator import SessionOrchestrator, SessionState

# Page config
st.set_page_config(
    page_title="BEAVR Control Center",
    page_icon="🦫",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom CSS for better styling
st.markdown(
    """
<style>
    .status-running { color: #00cc00; font-weight: bold; }
    .status-idle { color: #888888; }
    .status-error { color: #ff4444; font-weight: bold; }
    .stButton > button { width: 100%; }
</style>
""",
    unsafe_allow_html=True,
)


# Initialize session state
def init_session_state():
    """Initialize persistent session state."""
    if "process_manager" not in st.session_state:
        st.session_state.process_manager = ProcessManager()

    if "orchestrator" not in st.session_state:
        st.session_state.orchestrator = SessionOrchestrator(st.session_state.process_manager)


init_session_state()
orchestrator: SessionOrchestrator = st.session_state.orchestrator


# Header
st.title("🦫 BEAVR Control Center")
st.caption("Simulation & Teleoperation Control")

# Sidebar - Configuration
with st.sidebar:
    st.header("⚙️ Configuration")

    # Robot selection - from registry
    composed_robots = list_composed_robots()
    robot_names = [r.name for r in composed_robots]

    selected_robot_name = st.selectbox(
        "🤖 Robot Configuration",
        robot_names,
        help="Select the robot arm + hand/gripper combination to use",
    )

    selected_robot = get_composed_robot_by_name(selected_robot_name)

    if selected_robot:
        st.caption(selected_robot.description)

        # Show robot details in expander
        with st.expander("Robot Details", expanded=False):
            if selected_robot.arm:
                st.text(f"Arm: {selected_robot.arm}")
            st.text(f"Hand: {selected_robot.hand}")
            st.text(f"Scene: {selected_robot.scene.value}")

    # Laterality selection
    # Use config map keys for display (right, left, bimanual)
    laterality_options = [v.name for v in HandSide]
    # Default to right (which is what we set in config)
    default_idx = HandSide.right

    selected_laterality_str = st.selectbox(
        "🖐️ Laterality",
        laterality_options,
        index=default_idx,
        help="Which hand(s) to use for teleoperation",
    )
    # Convert back to enum for orchestrator
    selected_laterality = HandSide[selected_laterality_str]

    st.divider()

    st.subheader("🎮 Input Configuration")

    # Input Device Selection
    input_options = ["VR Headset", "Controller", "Keyboard"]
    selected_input = st.selectbox(
        "Input Device",
        input_options,
        index=0,
        help="Select the primary input device",
    )

    # Host Address Configuration
    host_address = st.text_input(
        "Host Address",
        value=DEFAULT_HOST_ADDRESS,
        help="IP address of this machine (for VR connection)",
    )

    st.divider()

    st.divider()
    st.subheader("🌐 Streaming & Graphics")

    enable_streaming = st.toggle(
        "Enable Video Streaming",
        value=True,
        help="Stream simulation video to web client using LiveKit",
    )

    # Use viewer is mutually exclusive with streaming for performance/headless reasons
    if enable_streaming:
        st.info("💡 Headless Mode: Sim Viewer disabled while streaming.")
        use_viewer = False
    else:
        use_viewer = st.checkbox("Enable Sim Viewer", value=True)

    with st.expander("🔧 Advanced Stream & Sim Settings", expanded=False):
        stream_camera = st.text_input("Stream Camera", value="overhead")
        col_res1, col_res2 = st.columns(2)
        with col_res1:
            res_w = st.number_input("Width", value=2560, step=8)
        with col_res2:
            res_h = st.number_input("Height", value=1440, step=8)

        stream_fps = st.number_input("Stream FPS", value=60, min_value=1, max_value=120)
        stream_bitrate = st.number_input(
            "Bitrate (bps)", value=8_000_000, step=1_000_000, help="8 Mbps = 8,000,000"
        )
        physics_rate = st.number_input(
            "Physics Rate (Hz)", value=480, step=10, help="Should be a multiple of FPS (e.g. 480 for 60fps)"
        )

    st.divider()

    st.subheader("📼 Recording Configuration")
    enable_recording = st.toggle("Enable Recording", value=False)

    # Get the current date and time
    now = datetime.now()

    # Format the datetime object as a string
    formatted_datetime = now.strftime("%Y-%m-%d-%H_%M_%S")

    dataset_dir = st.text_input(
        "Dataset Directory",
        value=f"./datasets/{formatted_datetime}teleop_data",
        disabled=not enable_recording,
        help="Directory where LeRobot dataset will be stored",
    )

# Main content area
col1, col2 = st.columns([2, 1])

with col1:
    st.header("🚀 Session Control")

    # Current status
    status = orchestrator.status

    # Status indicator
    status_colors = {
        SessionState.IDLE: "gray",
        SessionState.STARTING_SIM: "orange",
        SessionState.WAITING_FOR_SIM: "orange",
        SessionState.STARTING_TELEOP: "orange",
        SessionState.RUNNING: "green",
        SessionState.STOPPING: "orange",
        SessionState.ERROR: "red",
    }

    color = status_colors.get(status.state, "gray")
    st.markdown(f":{color}[Status: {status.message}]")

    # -------------------------------------------------------------------------
    # 1. LOGIC MOVED UP: Calculate status and render text BEFORE creating columns
    # -------------------------------------------------------------------------

    # Calculate initial disabled state
    start_disabled = status.state not in (SessionState.IDLE, SessionState.ERROR)

    # Perform VR Check
    if selected_input == "VR Headset" and not start_disabled:
        vr_connected = check_vr_connection()

        if vr_connected:
            st.markdown(":green[**VR Connected**]")
        else:
            st.markdown(":red[**VR Not Connected**] (Waiting for headset...)")
            start_disabled = True  # Disable the start button

            # Optional: 'Check Connection' button stays here (above the main buttons)
            if st.button("Check Connection", key="check_vr"):
                st.rerun()

    # -------------------------------------------------------------------------
    # 2. BUTTON COLUMNS: Now contain ONLY buttons, ensuring perfect alignment
    # -------------------------------------------------------------------------
    button_col1, button_col2 = st.columns(2)

    with button_col1:
        if st.button(
            "Start Session",
            disabled=start_disabled,
            use_container_width=True,
            type="primary",
        ):
            if selected_robot:
                with st.spinner("Starting session..."):
                    # ... (Your existing Start Logic) ...
                    teleop_config = TeleopClientConfig(
                        host_address=host_address,
                        robot_interface=True,
                        input_device=selected_input.lower().replace(" ", "_"),
                    )

                    sim_config = SimServerConfig(
                        physics_rate=physics_rate,
                        use_viewer=use_viewer,
                        enable_streaming=enable_streaming,
                        stream_camera=stream_camera,
                        stream_resolution=(res_w, res_h),
                        stream_fps=stream_fps,
                        stream_bitrate=stream_bitrate,
                        enable_recording=enable_recording,
                        dataset_dir=dataset_dir if enable_recording else None,
                    )

                    success, msg = orchestrator.start_session(
                        composed_robot=selected_robot,
                        laterality=selected_laterality,
                        sim_config=sim_config,
                        teleop_config=teleop_config,
                    )
                    if success:
                        st.success(msg)
                    else:
                        st.error(msg)
                st.rerun()

    with button_col2:
        # Stop button
        stop_disabled = status.state not in (SessionState.RUNNING, SessionState.ERROR)

        if st.button(
            "Stop Session",
            disabled=stop_disabled,
            use_container_width=True,
        ):
            with st.spinner("Stopping session..."):
                success, msg = orchestrator.stop_session()
                if success:
                    st.success(msg)
                else:
                    st.error(msg)
            st.rerun()

    # Recording Control Panel (only show if recording is enabled and session running)
    if status.state == SessionState.RUNNING:
        st.divider()
        st.subheader("📼 Recording Control")

        # Get current episode status
        episode_status = orchestrator.get_episode_status()

        if "error" not in episode_status:
            # Display current status
            ep_state = episode_status.get("state", "unknown")
            ep_id = episode_status.get("episode_id", 0)
            frame_count = episode_status.get("frame_count", 0)

            # Status indicator
            if ep_state == "idle":
                st.info("🔴 Recording not started. Click 'Start Recording' to begin.")
            elif ep_state == "recording":
                st.success(f"🔴 **Recording** Episode {ep_id} ({frame_count} frames)")
            elif ep_state == "paused":
                st.warning(f"⏸️ **Paused** Episode {ep_id} ({frame_count} frames)")
            else:
                st.info(f"Status: {ep_state}")

            # Control buttons
            rec_col1, rec_col2, rec_col3 = st.columns(3)

            with rec_col1:
                if ep_state == "idle":
                    if st.button("🎬 Start Recording", use_container_width=True, type="primary"):
                        success, msg = orchestrator.start_recording()
                        if success:
                            st.toast(msg)
                        else:
                            st.error(msg)
                        st.rerun()
                elif ep_state == "paused":
                    if st.button("▶️ Resume", use_container_width=True):
                        success, msg = orchestrator.resume_recording()
                        if success:
                            st.toast(msg)
                        else:
                            st.error(msg)
                        st.rerun()
                else:
                    if st.button("⏸️ Pause", use_container_width=True):
                        success, msg = orchestrator.pause_recording()
                        if success:
                            st.toast(msg)
                        else:
                            st.error(msg)
                        st.rerun()

            with rec_col2:
                if st.button(
                    "✅ Next Episode",
                    use_container_width=True,
                    disabled=(ep_state == "idle"),
                    help="Save current episode and start next one",
                ):
                    success, msg = orchestrator.next_episode()
                    if success:
                        st.toast(msg)
                    else:
                        st.error(msg)
                    st.rerun()

            with rec_col3:
                if st.button(
                    "🔄 Redo Episode",
                    use_container_width=True,
                    disabled=(ep_state == "idle"),
                    help="Discard current episode and redo it",
                ):
                    success, msg = orchestrator.redo_episode()
                    if success:
                        st.toast(msg)
                    else:
                        st.error(msg)
                    st.rerun()
        else:
            st.caption("Recording not enabled for this session")

    # Error display
    if status.error:
        st.error(f"**Error:** {status.error}")

    # Session info when running
    if status.state == SessionState.RUNNING and status.info:
        st.divider()
        st.subheader("📊 Session Info")

        info = status.info
        info_col1, info_col2 = st.columns(2)

        with info_col1:
            st.metric("Robots", ", ".join(info.robots))
            # Display laterality string from session info
            st.metric("Laterality", info.laterality_str.title())

        with info_col2:
            st.metric("Scene", info.scene.value if info.scene else "unknown")
            st.caption(f"Ports: Action={info.action_port}, Obs={info.observation_port}")

    # Video Stream
    if status.state == SessionState.RUNNING:
        st.divider()
        st.subheader("📺 Simulation Camera")
        stream_url = "http://localhost:8080"  # Default port
        st.components.v1.iframe(stream_url, height=500, scrolling=True)

with col2:
    st.header("📡 Component Status")

    # Sim server status
    sim_status = "Running" if status.sim_running else "Stopped"
    sim_color = "green" if status.sim_running else "gray"
    st.markdown(f"Simulation Server: :{sim_color}[{sim_status}]")

    # Teleop status
    teleop_status = "Running" if status.teleop_running else "Stopped"
    teleop_color = "green" if status.teleop_running else "gray"
    st.markdown(f"Teleop Client: :{teleop_color}[{teleop_status}]")

    # LiveKit Docker status (Check once per rerun)
    import subprocess

    try:
        docker_check = subprocess.run(
            ["docker", "ps", "--filter", "name=livekit", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
        )
        livekit_running = "livekit" in docker_check.stdout
        lk_status = "Running" if livekit_running else "Stopped"
        lk_color = "green" if livekit_running else "red"
        st.markdown(f"LiveKit Server: :{lk_color}[{lk_status}]")

        if not livekit_running and enable_streaming:
            st.warning("⚠️ LiveKit Docker is not running. It will be started upon session launch.")
    except Exception:
        st.error("Failed to check Docker status. Ensure Docker is installed and running.")

    # Future: Add more status indicators
    st.divider()
    st.caption("Tip: Use the VR headset to control the robot hands")

# Footer
st.divider()
st.caption("BEAVR Control Center v0.2.1 | [Documentation](https://github.com/ARCLab-MIT/beavr)")
