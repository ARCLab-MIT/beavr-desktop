"""BEAVR Control Center - Main Streamlit Application.

Provides a GUI for:
- Selecting robot combinations
- Starting/stopping teleop sessions
- Monitoring session status
"""

from datetime import datetime

import streamlit as st
from beavr_configs.core.enums import Command, HandSide
from beavr_configs.network import DEFAULT_PROFILE
from beavr_configs.sim.schemas import SimServerConfig
from beavr_configs.teleop import check_vr_connection
from beavr_configs.teleop.protocol import DEFAULT_HOST_ADDRESS
from beavr_configs.teleop.schemas import TeleopClientConfig
from beavr_sim.scenes import (
    get_composed_robot_by_name,
    list_composed_robots,
)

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
    .countdown-text {
        font-size: 48px;
        font-weight: bold;
        text-align: center;
        color: #ff4444;
        padding: 10px;
        background: rgba(255, 68, 68, 0.1);
        border-radius: 8px;
        margin: 5px 0;
    }
    .countdown-container {
        display: flex;
        align-items: center;
        justify-content: center;
        min-height: 80px;
    }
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

    if "hub_validated" not in st.session_state:
        st.session_state.hub_validated = False

    if "hub_validation_message" not in st.session_state:
        st.session_state.hub_validation_message = ""


init_session_state()
orchestrator: SessionOrchestrator = st.session_state.orchestrator


# Current status
status = orchestrator.status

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
    teleop_host = st.text_input(
        "Teleop Host",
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

    st.divider()

    st.subheader("📼 Recording Configuration")
    enable_recording = st.toggle("Enable Recording", value=False)
    countdown_break = st.slider(
        "Countdown Break (s)",
        min_value=0,
        max_value=10,
        value=3,
        help="Seconds to wait before recording starts",
    )

    # Get the current date and time
    now = datetime.now()

    # Format the datetime object as a string
    formatted_datetime = now.strftime("%Y-%m-%d-%H_%M_%S")

    dataset_dir = st.text_input(
        "Dataset Directory",
        value=f"./datasets/teleop_data_{formatted_datetime}",
        disabled=not enable_recording,
        help="Directory where LeRobot dataset will be stored",
    )

    st.divider()
    st.subheader("☁️ Hugging Face Hub")
    push_to_hub_enabled = st.toggle(
        "Push to Hub after recording",
        value=False,
        disabled=not enable_recording,
        help="Finalized dataset will be automatically pushed to HF Hub after recording stops",
    )

    if push_to_hub_enabled:
        vcol1, vcol2 = st.columns([3, 1])
        with vcol1:
            hf_repo_id = st.text_input(
                "HF Repo ID",
                value=st.session_state.get("hf_repo_id", ""),
                placeholder="username/dataset-name",
                help="Hugging Face repository ID to push to",
                label_visibility="collapsed" if st.session_state.get("hf_repo_id") else "visible",
            )
        with vcol2:
            if st.button("Validate", disabled=not hf_repo_id or status.state != SessionState.RUNNING):
                with st.spinner("Validating..."):
                    success, msg = orchestrator.validate_hub_access(hf_repo_id)
                    st.session_state["hub_validated"] = success
                    st.session_state["hub_validation_message"] = msg
                st.rerun()

        st.session_state["hf_repo_id"] = hf_repo_id
        st.session_state["push_to_hub_enabled"] = True

        # Show validation result
        if st.session_state.get("hub_validated"):
            st.success(st.session_state.get("hub_validation_message"))
        elif st.session_state.get("hub_validation_message"):
            st.error(st.session_state.get("hub_validation_message"))
    else:
        st.session_state["push_to_hub_enabled"] = False
        st.session_state["hub_validated"] = False
        st.session_state["hub_validation_message"] = ""

    # Manual push button (only shown if recording finished)
    # This remains as a fallback for manually pushing a finalized dataset
    with st.expander("Manual Push", expanded=False):
        st.caption(f"Target: {st.session_state.get('hf_repo_id', 'Not configured')}")
        if st.button(
            "Push to Hub now",
            disabled=status.state != SessionState.RUNNING,
            help="Push the finalized dataset to the Hugging Face Hub using the current configuration",
        ):
            with st.spinner("Pushing to Hub..."):
                success, msg = orchestrator.push_to_hub()
                if success:
                    st.success(msg)
                else:
                    st.error(msg)

# Main content area
col1, col2 = st.columns([2, 1])

with col1:
    st.header("🚀 Session Control")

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
                        host_address=teleop_host,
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
                        repo_id=hf_repo_id if enable_recording and push_to_hub_enabled else None,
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

            # Persistent Finalization/Push Indicators
            if st.session_state.get("dataset_finalizing"):
                st.warning("⏳ Dataset is still finalizing (moving moov atom, writing metadata)...")
            if st.session_state.get("dataset_pushing"):
                st.warning(f"☁️ Pushing dataset to Hub: {st.session_state.get('hf_repo_id')}...")

            # Control buttons
            rec_col1, rec_col2, rec_col3, rec_col4 = st.columns(4)

            with rec_col1:
                if ep_state == "idle":
                    # Disable if hub push enabled but not validated
                    rec_start_disabled = st.session_state.get(
                        "push_to_hub_enabled", False
                    ) and not st.session_state.get("hub_validated", False)

                    help_msg = "Validate Hub repo first" if rec_start_disabled else "Start Recording"

                    if st.button(
                        "🎬 Start Recording",
                        use_container_width=True,
                        type="primary",
                        disabled=rec_start_disabled,
                        help=help_msg,
                    ):
                        orchestrator.send_teleop_command(Command.reset)
                        st.session_state["countdown_active"] = True
                        st.session_state["countdown_remaining"] = countdown_break
                        st.session_state["pending_start_recording"] = True
                        st.session_state["dataset_finalizing"] = False
                        st.session_state["dataset_pushing"] = False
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
                    # Pause current recording before transition
                    orchestrator.pause_recording()
                    # Transition to next episode in PAUSED state
                    success, msg = orchestrator.next_episode(paused=True)
                    if success:
                        orchestrator.send_teleop_command(Command.reset)
                        st.session_state["countdown_active"] = True
                        st.session_state["countdown_remaining"] = countdown_break
                        st.session_state["pending_resume"] = True
                    else:
                        st.error(msg)
                        orchestrator.resume_recording()  # Resume if failed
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

            with rec_col4:
                if st.button(
                    "⏹️ Stop Recording",
                    use_container_width=True,
                    disabled=(ep_state == "idle"),
                    help="Save current episode and finalize dataset (required for valid LeRobot dataset)",
                ):
                    with st.spinner("Finalizing dataset..."):
                        st.session_state["dataset_finalizing"] = True
                        success, msg = orchestrator.stop_recording()
                        st.session_state["dataset_finalizing"] = False

                    if success:
                        st.success(msg)
                        # Automatic push to hub if enabled and validated
                        if st.session_state.get("push_to_hub_enabled") and st.session_state.get(
                            "hub_validated"
                        ):
                            repo_id = st.session_state.get("hf_repo_id")
                            with st.spinner("Pushing to Hub..."):
                                st.session_state["dataset_pushing"] = True
                                push_success, push_msg = orchestrator.push_to_hub()
                                st.session_state["dataset_pushing"] = False
                                if push_success:
                                    st.success(f"🚀 {push_msg}")
                                else:
                                    st.error(f"❌ Push failed: {push_msg}")
                    else:
                        st.session_state["dataset_finalizing"] = False
                        st.error(msg)
                    st.rerun()

            # Countdown display (shown below buttons, not over stream)
            if st.session_state.get("countdown_active", False):
                remaining = st.session_state.get("countdown_remaining", 0)
                if remaining > 0:
                    st.markdown(
                        f'<div class="countdown-container"><div class="countdown-text">Starting in {remaining}...</div></div>',
                        unsafe_allow_html=True,
                    )
                    import time

                    time.sleep(1)
                    st.session_state["countdown_remaining"] = remaining - 1
                    st.rerun()
                else:
                    # Countdown finished
                    st.session_state["countdown_active"] = False
                    if st.session_state.get("pending_start_recording", False):
                        st.session_state["pending_start_recording"] = False
                        success, msg = orchestrator.start_recording()
                        if success:
                            st.toast("Recording started!")
                        else:
                            st.error(msg)
                    elif st.session_state.get("pending_resume", False):
                        st.session_state["pending_resume"] = False
                        orchestrator.resume_recording()
                        st.toast(f"Episode {ep_id} started!")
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

        # Get current episode state for visual feedback
        ep_status = orchestrator.get_episode_status()
        is_recording = ep_status.get("state") == "recording"

        if is_recording:
            st.subheader("📺 Simulation Camera 🔴 RECORDING")
        else:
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
