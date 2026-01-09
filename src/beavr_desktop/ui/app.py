"""BEAVR Control Center - Main Streamlit Application.

Provides a GUI for:
- Selecting robot combinations
- Starting/stopping teleop sessions
- Monitoring session status
"""

from datetime import datetime
from pathlib import Path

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
    /* Recording View full-screen styles */
    .recording-view-container {
        width: 100%;
        padding: 16px;
    }
    .recording-status-badge {
        display: inline-block;
        padding: 4px 12px;
        border-radius: 16px;
        font-weight: bold;
        font-size: 14px;
        margin-bottom: 8px;
    }
    .badge-recording {
        background: #ff4444;
        color: white;
        animation: pulse 1.5s infinite;
    }
    .badge-paused {
        background: #ffaa00;
        color: black;
    }
    .badge-idle {
        background: #888888;
        color: white;
    }
    @keyframes pulse {
        0% { opacity: 1; }
        50% { opacity: 0.7; }
        100% { opacity: 1; }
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
    # Store in session state for Recording View access
    st.session_state["countdown_break"] = countdown_break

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

    # Store the current dataset dir for post-recording push
    if enable_recording:
        st.session_state["current_dataset_dir"] = dataset_dir

    # Hugging Face Hub configuration
    st.divider()
    st.subheader("☁️ Hugging Face Hub")
    push_to_hub_enabled = st.toggle(
        "Push to Hub after recording",
        value=False,
        disabled=not enable_recording,
        help="Dataset will be pushed to HF Hub after recording stops",
    )

    if push_to_hub_enabled:
        vcol1, vcol2 = st.columns([3, 1])
        with vcol1:
            hf_repo_id = st.text_input(
                "HF Repo ID",
                value=st.session_state.get("hf_repo_id", ""),
                placeholder="username/dataset-name",
                help="Hugging Face repository ID to push to",
                disabled=status.state == SessionState.RUNNING,
            )
        with vcol2:
            if st.button(
                "Validate",
                disabled=not hf_repo_id or status.state == SessionState.RUNNING,
            ):
                with st.spinner("Validating..."):
                    # Validate using the static method (doesn't need running session)
                    from beavr_sim.recording.dataset_recorder import DatasetRecorder

                    success, msg = DatasetRecorder.validate_hub_access(hf_repo_id)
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

        # Note about validation
        if not st.session_state.get("hub_validated") and hf_repo_id:
            st.caption("⚠️ Click Validate before starting the session")
    else:
        st.session_state["push_to_hub_enabled"] = False
        st.session_state["hub_validated"] = False
        st.session_state["hub_validation_message"] = ""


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
        vr_connected = check_vr_connection(host=teleop_host)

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
                        # Track if this is a recording session for tab navigation
                        st.session_state["recording_session_active"] = enable_recording
                        st.session_state["stream_resolution"] = (res_w, res_h)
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
                    # Clear recording session state
                    st.session_state["recording_session_active"] = False
                    st.session_state["show_push_dialog"] = False
                else:
                    st.error(msg)
            st.rerun()

    # Recording Control Panel (only show if recording is enabled and session running)
    # This now only shows a minimal status when NOT in recording view tab
    if status.state == SessionState.RUNNING and not st.session_state.get("recording_session_active"):
        # Non-recording session: show basic recording status
        st.divider()
        episode_status = orchestrator.get_episode_status()
        if "error" not in episode_status:
            ep_state = episode_status.get("state", "unknown")
            if ep_state != "idle":
                st.info(f"Recording status: {ep_state}")
        else:
            st.caption("Recording not enabled for this session")

    # Error display
    if status.error:
        st.error(f"**Error:** {status.error}")

    # Session info when running (only in control panel, not recording view)
    if status.state == SessionState.RUNNING and status.info:
        st.divider()
        st.subheader("📊 Session Info")

        info = status.info
        info_col1, info_col2 = st.columns(2)

        with info_col1:
            st.metric("Robots", ", ".join(info.robots))
            st.metric("Laterality", info.laterality_str.title())

        with info_col2:
            st.metric("Scene", info.scene.value if info.scene else "unknown")
            st.caption(f"Ports: Action={info.action_port}, Obs={info.observation_port}")

    # Video Stream (for non-recording sessions)
    if status.state == SessionState.RUNNING and not st.session_state.get("recording_session_active"):
        st.divider()
        st.subheader("📺 Simulation Camera")
        stream_url = "http://localhost:8080"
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

# =============================================================================
# Recording View - Full screen video with episode controls
# Displayed when recording session is active
# =============================================================================
if status.state == SessionState.RUNNING and st.session_state.get("recording_session_active"):
    st.divider()
    st.header("📺 Recording View")

    # Get current episode status
    episode_status = orchestrator.get_episode_status()
    ep_state = episode_status.get("state", "unknown") if "error" not in episode_status else "idle"
    ep_id = episode_status.get("episode_id", 0) if "error" not in episode_status else 0
    frame_count = episode_status.get("frame_count", 0) if "error" not in episode_status else 0

    # Recording status badge
    if ep_state == "recording":
        st.markdown(
            '<span class="recording-status-badge badge-recording">🔴 RECORDING</span>',
            unsafe_allow_html=True,
        )
    elif ep_state == "paused":
        st.markdown(
            '<span class="recording-status-badge badge-paused">⏸️ PAUSED</span>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            '<span class="recording-status-badge badge-idle">⚫ IDLE</span>',
            unsafe_allow_html=True,
        )

    # Episode info
    if ep_state != "idle":
        st.caption(f"Episode {ep_id} • {frame_count} frames")

    # Full-screen video stream with margins
    stream_url = "http://localhost:8080"
    # Calculate height based on aspect ratio and available width
    # Use stored resolution or default to 16:9
    res = st.session_state.get("stream_resolution", (1280, 720))
    aspect_ratio = res[1] / res[0] if res[0] > 0 else 0.5625
    # Target ~90% of viewport width with margin, estimate ~800px effective width
    stream_height = int(min(800, 1200) * aspect_ratio) + 50  # Add some padding
    st.components.v1.iframe(stream_url, height=stream_height, scrolling=False)

    st.divider()

    # Countdown display (if active)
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
            # Countdown finished - start/resume recording
            st.session_state["countdown_active"] = False
            if st.session_state.get("pending_start_recording", False):
                st.session_state["pending_start_recording"] = False
                # Resume teleop movement first
                orchestrator.send_teleop_command(Command.resume)
                success, msg = orchestrator.start_recording()
                if success:
                    st.toast("Recording started!")
                else:
                    st.error(msg)
            elif st.session_state.get("pending_resume", False):
                st.session_state["pending_resume"] = False
                # Resume teleop movement first
                orchestrator.send_teleop_command(Command.resume)
                orchestrator.resume_recording()
                st.toast(f"Episode {ep_id} started!")
            st.rerun()

    # Episode control buttons
    st.subheader("🎬 Episode Controls")
    rec_col1, rec_col2, rec_col3, rec_col4 = st.columns(4)

    # Read sidebar countdown_break value from session state or use default
    countdown_val = st.session_state.get("countdown_break", 3)

    with rec_col1:
        if ep_state == "idle":
            if st.button(
                "🎬 Start Recording",
                use_container_width=True,
                type="primary",
                key="rec_start_btn",
            ):
                orchestrator.send_teleop_command(Command.reset)
                st.session_state["countdown_active"] = True
                st.session_state["countdown_remaining"] = countdown_val
                st.session_state["pending_start_recording"] = True
                st.session_state["dataset_finalizing"] = False
                st.session_state["show_push_dialog"] = False
                st.rerun()
        elif ep_state == "paused":
            if st.button("▶️ Resume", use_container_width=True, key="rec_resume_btn"):
                success, msg = orchestrator.resume_recording()
                if success:
                    st.toast(msg)
                else:
                    st.error(msg)
                st.rerun()
        else:
            if st.button("⏸️ Pause", use_container_width=True, key="rec_pause_btn"):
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
            key="rec_next_btn",
        ):
            # Pause teleop during episode transition
            orchestrator.send_teleop_command(Command.pause)
            orchestrator.pause_recording()
            success, msg = orchestrator.next_episode(paused=True)
            if success:
                orchestrator.send_teleop_command(Command.reset)
                st.session_state["countdown_active"] = True
                st.session_state["countdown_remaining"] = countdown_val
                st.session_state["pending_resume"] = True
            else:
                st.error(msg)
                orchestrator.resume_recording()
            st.rerun()

    with rec_col3:
        if st.button(
            "🔄 Redo Episode",
            use_container_width=True,
            disabled=(ep_state == "idle"),
            help="Discard current episode and redo it",
            key="rec_redo_btn",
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
            help="Save current episode and finalize dataset",
            key="rec_stop_btn",
        ):
            # Pause teleop when stopping recording
            orchestrator.send_teleop_command(Command.pause)
            with st.spinner("Finalizing dataset..."):
                st.session_state["dataset_finalizing"] = True
                success, msg = orchestrator.stop_recording()
                st.session_state["dataset_finalizing"] = False

            if success:
                st.success(msg)
                # Show push dialog if push to hub was enabled
                if st.session_state.get("push_to_hub_enabled"):
                    st.session_state["show_push_dialog"] = True
                st.session_state["recording_finished"] = True
            else:
                st.error(msg)
            st.rerun()

    # Push to Hub Dialog (shown after recording stops)
    if st.session_state.get("show_push_dialog"):
        st.divider()
        st.subheader("☁️ Push Dataset to Hugging Face Hub")

        # Get the configured repo_id from session state
        configured_repo_id = st.session_state.get("hf_repo_id", "")
        current_dataset = st.session_state.get("current_dataset_dir", "")
        dataset_name = Path(current_dataset).name if current_dataset else "Unknown"

        if configured_repo_id:
            st.info(f"**Dataset:** `{dataset_name}`\n\n**Target Repository:** `{configured_repo_id}`")

            # Push button with progress
            push_col1, push_col2 = st.columns([1, 1])
            with push_col1:
                if st.button(
                    "🚀 Push to Hub",
                    use_container_width=True,
                    type="primary",
                ):
                    st.session_state["dataset_pushing"] = True
                    st.session_state["push_error"] = None
                    st.rerun()

            with push_col2:
                if st.button("❌ Skip", use_container_width=True):
                    st.session_state["show_push_dialog"] = False
                    st.rerun()

            # Handle push in progress
            if st.session_state.get("dataset_pushing"):
                progress_placeholder = st.empty()
                with progress_placeholder:
                    with st.spinner(f"Pushing {dataset_name} to {configured_repo_id}..."):
                        # The push operation - this may take a while
                        push_success, push_msg = orchestrator.push_to_hub()
                        st.session_state["dataset_pushing"] = False

                        if push_success:
                            st.success(f"🎉 Successfully pushed to Hub!\n\n{push_msg}")
                            st.session_state["show_push_dialog"] = False
                        else:
                            st.session_state["push_error"] = push_msg

                st.rerun()

            # Show error if push failed
            if st.session_state.get("push_error"):
                st.error(f"❌ Push failed:\n\n```\n{st.session_state['push_error']}\n```")
                if st.button("Retry"):
                    st.session_state["push_error"] = None
                    st.session_state["dataset_pushing"] = True
                    st.rerun()
        else:
            st.warning("No Hub repository was configured. Dataset saved locally only.")
            st.caption(f"Dataset location: `{current_dataset}`")
            if st.button("Close"):
                st.session_state["show_push_dialog"] = False
                st.rerun()

# Footer
st.divider()
st.caption("BEAVR Control Center v0.2.1 | [Documentation](https://github.com/ARCLab-MIT/beavr)")
