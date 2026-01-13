"""BEAVR Control Center - Main Streamlit Application.

Provides a GUI for:
- Selecting robot combinations
- Starting/stopping teleop sessions
- Monitoring session status
"""

import logging
from datetime import datetime
from pathlib import Path

import streamlit as st
from beavr_configs.cameras.defaults import DEFAULT_PROFILE
from beavr_configs.core.enums import HandSide
from beavr_configs.robots import get_available_robots
from beavr_configs.sim.schemas import RuleInfoKey, SimServerConfig
from beavr_configs.teleop import check_vr_connection
from beavr_configs.teleop.protocol import DEFAULT_TELEOP_HOST
from beavr_configs.teleop.schemas import TeleopClientConfig

from beavr_desktop.session.manager import ProcessManager
from beavr_desktop.session.orchestrator import SessionOrchestrator, SessionState

logger = logging.getLogger(__name__)
# Suppress noisy PIL logs
logging.getLogger("PIL").setLevel(logging.WARNING)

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

    if "last_scene" not in st.session_state:
        st.session_state.last_scene = None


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

    # Task selection
    from beavr_configs.sim.protocol import SceneId
    from beavr_configs.sim.scenes import list_available_scenes as list_scenes, load_scene_yaml

    available_scenes = list_scenes()
    selected_scene_str = st.selectbox(
        "🎯 Active Task",
        available_scenes,
        index=0,
        format_func=lambda x: x.replace("_", " ").title(),
        help="Select the environment and task rules to load",
    )
    selected_scene = SceneId(selected_scene_str)

    # Robot selection - separate arm and hand/gripper dropdowns
    all_robots = get_available_robots()
    available_arms = [r for r in all_robots if r.startswith("arm_")]
    available_hands = [r for r in all_robots if r.startswith("hand_") or r.startswith("gripper_")]
    hand_options = ["None"] + available_hands

    # Handle automatic defaulting when scene changes
    if st.session_state.last_scene != selected_scene:
        # Load defaults from scene YAML
        try:
            scene_yaml = load_scene_yaml(selected_scene)
            scene_robots = scene_yaml.get("robots", [])

            # Find arm and hand
            default_arm = None
            default_hand = "None"

            for rob in scene_robots:
                cfg = rob.get("config")
                if cfg in available_arms:
                    default_arm = cfg
                elif cfg in available_hands:
                    default_hand = cfg

            # Update session state
            if default_arm and default_arm in available_arms:
                st.session_state.selected_arm_idx = available_arms.index(default_arm)
            else:
                st.session_state.selected_arm_idx = 0

            if default_hand in hand_options:
                st.session_state.selected_hand_idx = hand_options.index(default_hand)
            else:
                st.session_state.selected_hand_idx = 0

        except Exception as e:
            logger.error(f"Failed to load scene defaults: {e}")
            st.session_state.selected_arm_idx = 0
            st.session_state.selected_hand_idx = 0

        st.session_state.last_scene = selected_scene

    selected_arm = st.selectbox(
        "🦾 Arm",
        available_arms,
        index=st.session_state.get("selected_arm_idx", 0),
        help="Select the robot arm to use",
        key="arm_selector",
        on_change=lambda: st.session_state.update(
            {"selected_arm_idx": available_arms.index(st.session_state.arm_selector)}
        ),
    )

    selected_hand_raw = st.selectbox(
        "🤚 Hand / Gripper",
        hand_options,
        index=st.session_state.get("selected_hand_idx", 0),
        help="Select the end effector (hand or gripper), or None for arm-only",
        key="hand_selector",
        on_change=lambda: st.session_state.update(
            {"selected_hand_idx": hand_options.index(st.session_state.hand_selector)}
        ),
    )
    selected_hand = None if selected_hand_raw == "None" else selected_hand_raw

    # Build robot_names list for session
    robot_names_for_session = [selected_arm] if selected_arm else []
    if selected_hand:
        robot_names_for_session.append(selected_hand)

    # Show selected configuration
    with st.expander("Robot Details", expanded=False):
        st.text(f"Arm: {selected_arm or 'None'}")
        st.text(f"Hand/Gripper: {selected_hand or 'None'}")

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
        value=DEFAULT_TELEOP_HOST,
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

    # Scan for existing datasets early (used for resume and playback)
    from pathlib import Path

    datasets_dir = Path("./datasets")
    available_datasets = []
    if datasets_dir.exists():
        available_datasets = sorted(
            [d.name for d in datasets_dir.iterdir() if d.is_dir() and (d / "meta" / "info.json").exists()],
            reverse=True,  # Most recent first
        )

    enable_recording = st.toggle("Enable Recording", value=False)
    auto_next_episode = st.toggle(
        "Auto Next Episode",
        value=True,
        help="Automatically start the next episode after success or timeout",
    )
    countdown_break = st.slider(
        "Countdown Break (s)",
        min_value=0,
        max_value=10,
        value=3,
        help="Seconds to wait before recording starts",
    )
    max_episodes = st.number_input(
        "Max Episodes",
        min_value=0,
        value=0,
        help="Stop recording automatically after this many successful episodes (0 = no limit)",
    )
    # Store in session state for Recording View access
    st.session_state["countdown_break"] = countdown_break

    # Resume from existing dataset option
    resume_recording = st.toggle(
        "Resume from Existing Dataset",
        value=False,
        disabled=not enable_recording,
        help="Continue adding episodes to an existing dataset instead of creating a new one",
    )

    resume_dataset_path = None
    resume_repo_id = st.session_state.get("resume_repo_id", "")
    if resume_recording and enable_recording:
        resume_source = st.radio(
            "Resume Source",
            ["Local", "HF Hub"],
            horizontal=True,
            index=0,
            help="Choose whether to resume from a local directory or a repository on Hugging Face Hub",
        )

        if resume_source == "Local":
            if available_datasets:
                resume_dataset = st.selectbox(
                    "Local Dataset to Resume",
                    available_datasets,
                    index=0,
                    help="Select a locally recorded dataset to continue recording to",
                )
                resume_dataset_path = str(datasets_dir / resume_dataset)
                st.caption(f"📂 Will resume recording to: `{resume_dataset_path}`")
            else:
                st.warning("No existing datasets found in ./datasets/")
                # Don't force disable, they might want to use Hub instead
        else:  # HF Hub
            vcol1, vcol2 = st.columns([3, 1])
            with vcol1:
                resume_repo_id = st.text_input(
                    "HF Repo ID to Resume",
                    value=resume_repo_id,
                    placeholder="username/dataset-name",
                    help="Enter the repository ID from Hugging Face Hub to download and resume",
                )
            with vcol2:
                if st.button("Download Check", key="validate_resume", disabled=not resume_repo_id):
                    with st.spinner("Checking..."):
                        from huggingface_hub import HfApi

                        api = HfApi()
                        try:
                            api.repo_info(resume_repo_id, repo_type="dataset")
                            st.toast(f"✅ Found {resume_repo_id} on Hub")
                        except Exception as e:
                            st.error(f"❌ Not found: {e}")

            st.session_state["resume_repo_id"] = resume_repo_id
            if resume_repo_id:
                # Local directory for Hub datasets (use underscore for namespace)
                hub_dir_name = resume_repo_id.replace("/", "_")
                resume_dataset_path = str(datasets_dir / hub_dir_name)
                st.caption(f"📂 Repository will be cached/resumed at: `{resume_dataset_path}`")
    else:
        resume_source = None

    # New dataset configuration (only show if not resuming)
    if not resume_recording:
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
    else:
        dataset_dir = None

    # Store the current dataset dir for post-recording push
    if enable_recording:
        st.session_state["current_dataset_dir"] = resume_dataset_path if resume_recording else dataset_dir

    # Hugging Face Hub configuration
    st.divider()
    st.subheader("☁️ Hugging Face Hub")
    push_to_hub_enabled = st.toggle(
        "Push to Hub after recording",
        value=False,
        disabled=not enable_recording,
        help="Dataset will be pushed to HF Hub after recording stops",
    )

    hf_repo_id = st.session_state.get("hf_repo_id", "")
    if push_to_hub_enabled:
        vcol1, vcol2 = st.columns([3, 1])
        with vcol1:
            hf_repo_id = st.text_input(
                "HF Repo ID",
                value=hf_repo_id,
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

    # Episode Playback Configuration
    st.divider()
    st.subheader("▶️ Episode Playback")

    # Note: datasets_dir and available_datasets are defined earlier in Recording Configuration

    if available_datasets:
        playback_dataset = st.selectbox(
            "Dataset",
            available_datasets,
            index=0,
            help="Select a recorded dataset to play back",
            disabled=status.state != SessionState.RUNNING,
        )

        # Load episode count from dataset metadata
        playback_dataset_path = str(datasets_dir / playback_dataset) if playback_dataset else ""
        total_episodes = 0
        dataset_fps = 30
        if playback_dataset_path:
            try:
                import json

                meta_path = Path(playback_dataset_path) / "meta" / "info.json"
                if meta_path.exists():
                    with open(meta_path) as f:
                        meta = json.load(f)
                    total_episodes = meta.get("total_episodes", 0)
                    dataset_fps = meta.get("fps", 30)
            except Exception:
                pass

        if total_episodes > 0:
            playback_episode = st.number_input(
                "Episode",
                min_value=0,
                max_value=total_episodes - 1,
                value=0,
                help=f"Dataset has {total_episodes} episodes @ {dataset_fps} fps",
                disabled=status.state != SessionState.RUNNING,
            )
            st.session_state["playback_dataset_path"] = playback_dataset_path
            st.session_state["playback_episode"] = playback_episode
        else:
            st.caption("No episodes found in selected dataset")
    else:
        st.caption("No datasets found in ./datasets/")
        st.caption("Record some episodes first!")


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
            if robot_names_for_session:
                with st.spinner("Starting session..."):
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
                        dataset_dir=dataset_dir if enable_recording and not resume_recording else None,
                        resume_dataset=resume_dataset_path if enable_recording and resume_recording else None,
                        repo_id=(resume_repo_id if resume_source == "HF Hub" else hf_repo_id)
                        if enable_recording
                        else None,
                        max_episodes=max_episodes if enable_recording and max_episodes > 0 else None,
                    )

                    success, msg = orchestrator.start_session(
                        robot_names=robot_names_for_session,
                        scene=selected_scene,
                        laterality=selected_laterality,
                        sim_config=sim_config,
                        teleop_config=teleop_config,
                    )
                    if success:
                        st.success(msg)
                        st.session_state["recording_session_active"] = enable_recording
                        st.session_state["stream_resolution"] = (res_w, res_h)
                    else:
                        st.error(msg)
                st.rerun()
            else:
                st.error("Please select at least one robot (arm or hand)")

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

    # Fetch task status once if running
    task_status = {}
    if status.state == SessionState.RUNNING:
        task_status = orchestrator.get_task_status()

    # Session info when running
    if status.state == SessionState.RUNNING:
        st.divider()

        # Task Monitoring Card
        if "error" not in task_status:
            st.subheader("🎯 Task Monitoring")
            t_col1, t_col2, t_col3 = st.columns(3)

            reward = task_status.get("reward", 0.0)
            terminated = task_status.get("terminated", False)
            info = task_status.get("info", {})

            with t_col1:
                st.metric("Reward", f"{reward:.2f}")

            with t_col2:
                # Show success/fail badge
                if terminated:
                    if info.get(RuleInfoKey.IS_SUCCESS.value):
                        st.success("✅ SUCCESS")
                    else:
                        st.error("❌ FAILED")
                else:
                    st.info("🏃 RUNNING")

            with t_col3:
                # Show distance if available
                dist = info.get(RuleInfoKey.DISTANCE.value)
                if dist is not None:
                    st.metric("Distance to Goal", f"{dist:.3f}m")

            # Progress bar for distance (capped at 1m for visualization)
            if dist is not None:
                progress = max(0.0, min(1.0, 1.0 - dist))
                st.progress(progress, text=f"Proximity: {progress * 100:.1f}%")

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

        # Episode Playback Controls (only when session is running and not recording)
        st.divider()
        st.subheader("▶️ Episode Playback")

        # Get playback status
        playback_status = orchestrator.get_playback_status()
        is_playing = playback_status.get("is_playing", False)

        if is_playing:
            # Show playback progress
            current_frame = playback_status.get("current_frame", 0)
            total_frames = playback_status.get("total_frames", 1)
            progress = playback_status.get("progress", 0)
            episode_idx = playback_status.get("episode_index", 0)

            st.info(f"🎬 Playing episode {episode_idx}: frame {current_frame}/{total_frames}")
            st.progress(progress, text=f"Progress: {progress * 100:.1f}%")

            if st.button("⏹️ Stop Playback", use_container_width=True):
                success, msg = orchestrator.stop_playback()
                if success:
                    st.toast("Playback stopped")
                else:
                    st.error(msg)
                st.rerun()
        else:
            # Show playback start controls
            playback_dataset_path = st.session_state.get("playback_dataset_path", "")
            playback_episode = st.session_state.get("playback_episode", 0)

            if playback_dataset_path:
                st.caption(f"Dataset: `{playback_dataset_path}`")
                st.caption(f"Episode: {playback_episode}")

                if st.button("▶️ Start Playback", use_container_width=True, type="primary"):
                    with st.spinner("Loading episode..."):
                        success, msg = orchestrator.start_playback(playback_dataset_path, playback_episode)
                    if success:
                        st.toast(msg)
                    else:
                        st.error(msg)
                    st.rerun()
            else:
                st.caption("Select a dataset and episode in the sidebar to enable playback")

        # Auto-refresh while playing
        if is_playing:
            import time

            time.sleep(0.5)
            st.rerun()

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

    # Re-fetch task status for Recording View (fresh data)
    task_status = orchestrator.get_task_status()

    # Get current episode status
    episode_status = orchestrator.get_episode_status()
    ep_state = episode_status.get("state", "unknown") if "error" not in episode_status else "idle"
    ep_id = episode_status.get("episode_id", 0) if "error" not in episode_status else 0
    frame_count = episode_status.get("frame_count", 0) if "error" not in episode_status else 0

    # Task Monitoring in Recording View (inline, always fresh)
    if "error" not in task_status:
        t_col1, t_col2, t_col3, t_col4 = st.columns(4)
        reward = task_status.get("reward", 0.0)
        terminated = task_status.get("terminated", False)
        info = task_status.get("info", {})

        with t_col1:
            st.metric("Reward", f"{reward:.2f}")

        with t_col2:
            if terminated:
                if info.get(RuleInfoKey.IS_SUCCESS.value):
                    st.success("✅ SUCCESS")
                else:
                    st.error("❌ FAILED")
            else:
                st.info("🏃 RUNNING")

        with t_col3:
            dist = info.get(RuleInfoKey.DISTANCE.value)
            if dist is not None:
                st.metric("Distance to Goal", f"{dist:.3f}m")

        with t_col4:
            recorded_count = max(0, ep_id - 1)
            max_ep = episode_status.get("max_episodes")
            if max_ep:
                st.metric("Recorded", f"{recorded_count} / {max_ep}")
            else:
                st.metric("Recorded", str(recorded_count))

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
    recorded_count = max(0, ep_id - 1)
    max_ep = episode_status.get("max_episodes")
    if ep_state != "idle":
        ep_info = f"Episode {ep_id}"
        if max_ep:
            ep_info += f" of {max_ep}"
        st.caption(f"{ep_info} • {frame_count} frames • {recorded_count} recorded so far")

    # Auto-transition on success (if recording)
    if "error" not in task_status:
        # Check if task status matches current episode to avoid race conditions during transitions
        task_ep_id = task_status.get("episode_id")

        if task_ep_id is not None and int(task_ep_id) == int(ep_id):
            logger.info(
                f"🔄 Processing task status for episode {ep_id} (task_ep_id={task_ep_id}, terminated={task_status.get('terminated')})"
            )
            terminated = task_status.get("terminated", False)
            info = task_status.get("info", {})
            # Use .value since keys become strings after JSON serialization
            is_success = info.get(RuleInfoKey.IS_SUCCESS.value, False)

            # --- Auto-transition Logic with Debouncing ---
            # Avoid multiple triggers for the same episode ID (race condition)
            last_triggered = st.session_state.get("last_auto_transition_ep", -1)

            if (
                (terminated or task_status.get("truncated", False))
                and auto_next_episode
                and ep_state == "recording"
                and int(ep_id) != last_triggered
            ):
                # Mark this episode as already triggered for transition
                st.session_state["last_auto_transition_ep"] = int(ep_id)

                # Determine appropriate message
                msg = (
                    "✅ Task Success! Transitioning..."
                    if is_success
                    else "⏱️ Episode Terminated. Transitioning..."
                )
                st.toast(msg)
                logger.info(f"🏁 Auto-transition triggered for Ep {ep_id}: {msg}")

                # Trigger same logic as 'Next Episode' button
                countdown_val = st.session_state.get("countdown_break", 3)
                orchestrator.prepare_for_episode()
                orchestrator.pause_recording()
                success, msg = orchestrator.next_episode(paused=True)
                if success:
                    st.session_state["countdown_active"] = True
                    st.session_state["countdown_remaining"] = countdown_val
                    st.session_state["pending_resume"] = True
                else:
                    st.error(f"❌ Failed to transition to next episode: {msg}")
                st.rerun()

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
    countdown_active = st.session_state.get("countdown_active", False)
    if countdown_active:
        remaining = st.session_state.get("countdown_remaining", 0)
        if remaining > 0:
            st.markdown(
                f'<div class="countdown-container"><div class="countdown-text">Starting in {remaining}...</div></div>',
                unsafe_allow_html=True,
            )

            # Cancel button during countdown - allows stopping without creating a trash episode
            if st.button("⏹️ Cancel & Stop Recording", use_container_width=True, type="secondary"):
                # Clear all pending states
                st.session_state["countdown_active"] = False
                st.session_state["pending_start_recording"] = False
                st.session_state["pending_resume"] = False

                # Stop recording cleanly - this saves any previous episode and finalizes dataset
                with st.spinner("Finalizing dataset..."):
                    st.session_state["dataset_finalizing"] = True
                    success, msg = orchestrator.stop_recording()
                    st.session_state["dataset_finalizing"] = False

                if success:
                    st.success("Recording stopped cleanly (previous episode saved)")
                    # Show push dialog if push to hub was enabled
                    if st.session_state.get("push_to_hub_enabled"):
                        st.session_state["show_push_dialog"] = True
                    st.session_state["recording_finished"] = True
                else:
                    st.error(msg)
                st.rerun()

            import time

            time.sleep(1)
            st.session_state["countdown_remaining"] = remaining - 1
            st.rerun()
        else:
            # Countdown finished - start/resume recording
            st.session_state["countdown_active"] = False
            if st.session_state.get("pending_start_recording", False):
                st.session_state["pending_start_recording"] = False
                # Finish transition (reset + resume) via orchestrator
                orchestrator.finish_episode_transition()
                success, msg = orchestrator.start_recording()
                if success:
                    st.toast("Recording started!")
                else:
                    st.error(msg)
            elif st.session_state.get("pending_resume", False):
                st.session_state["pending_resume"] = False
                # Finish transition (reset + resume) via orchestrator
                orchestrator.finish_episode_transition()

                # Resume recording
                success, msg = orchestrator.resume_recording()
                if success:
                    episode_status = orchestrator.get_episode_status()
                    current_ep_id = (
                        episode_status.get("episode_id", 0) if "error" not in episode_status else 0
                    )
                    st.toast(f"Episode {current_ep_id} started!")
                else:
                    st.error(f"Failed to resume: {msg}")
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
                orchestrator.prepare_for_episode()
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
            # Use high-level orchestration to prepare and transition
            orchestrator.prepare_for_episode()
            orchestrator.pause_recording()
            success, msg = orchestrator.next_episode(paused=True)
            if success:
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
            # Use high-level orchestration to prepare and transition for Redo
            orchestrator.prepare_for_episode()
            orchestrator.pause_recording()
            success, msg = orchestrator.redo_episode(paused=True)
            if success:
                st.session_state["countdown_active"] = True
                st.session_state["countdown_remaining"] = countdown_val
                st.session_state["pending_resume"] = True
            else:
                st.error(msg)
                orchestrator.resume_recording()
            st.rerun()

    with rec_col4:
        if st.button(
            "⏹️ Stop Recording",
            use_container_width=True,
            disabled=(ep_state == "idle"),
            help="Save current episode and finalize dataset",
            key="rec_stop_btn",
        ):
            with st.spinner("Finalizing dataset..."):
                st.session_state["dataset_finalizing"] = True
                # orchestrator.stop_recording() now handles pausing teleop internally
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

    # Auto-refresh every 2 seconds when actively recording (not in countdown or pushing)
    if (
        ep_state == "recording"
        and not st.session_state.get("countdown_active", False)
        and not st.session_state.get("show_push_dialog", False)
    ):
        import time

        time.sleep(2)
        st.rerun()

# Footer
st.divider()
st.caption("BEAVR Control Center v0.2.1 | [Documentation](https://github.com/ARCLab-MIT/beavr)")
