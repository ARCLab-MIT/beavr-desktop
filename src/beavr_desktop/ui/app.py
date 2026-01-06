"""BEAVR Control Center - Main Streamlit Application.

Provides a GUI for:
- Selecting robot combinations
- Starting/stopping teleop sessions
- Monitoring session status
"""

import streamlit as st
from beavr_configs.shared.enums import HAND_SIDE_ENUM
from beavr_configs.teleop.protocol import DEFAULT_HOST_ADDRESS
from beavr_configs.teleop.schemas import TeleopClientConfig
from beavr_network.schemas.fbs.teleop.HandSide import HandSide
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
    laterality_options = list(HAND_SIDE_ENUM.keys())
    # Default to right (which is what we set in config)
    default_idx = HandSide.right

    selected_laterality_str = st.selectbox(
        "🖐️ Laterality",
        laterality_options,
        index=default_idx,
        help="Which hand(s) to use for teleoperation",
    )
    # Convert back to enum for orchestrator
    selected_laterality = HAND_SIDE_ENUM[selected_laterality_str]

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

    # Advanced settings
    with st.expander("🔧 Advanced Settings", expanded=False):
        use_viewer = st.checkbox("Enable Sim Viewer", value=True)
        enable_streaming = st.checkbox("Enable Video Streaming", value=False)

# Main content area
col1, col2 = st.columns([2, 1])

with col1:
    st.header("🚀 Session Control")

    # Current status
    status = orchestrator.status

    # Status indicator (Colors only, no emojis as requested)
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

    # Control buttons
    button_col1, button_col2 = st.columns(2)

    with button_col1:
        # Start button - disabled if already running
        start_disabled = status.state not in (SessionState.IDLE, SessionState.ERROR)

        # VR Connection Check Logic
        vr_connected = False
        if selected_input == "VR Headset" and not start_disabled:
            # Check connection status
            # We use a placeholder to show status
            status_container = st.empty()

            # Simple check (non-blocking) - requires user to refresh or rely on frequent re-runs
            # In Streamlit, automatic continuous polling can be tricky without `st.rerun` loop which is heavy.
            # We will do a check right now.
            vr_connected = check_vr_connection()

            if vr_connected:
                status_container.markdown(":green[**VR Connected**]")
            else:
                status_container.markdown(":red[**VR Not Connected**] (Waiting for headset...)")
                start_disabled = True
                # Optional: Add a refresh button or rely on manual refresh
                if st.button("Check Connection", key="check_vr"):
                    st.rerun()

        if st.button(
            "Start Session",
            disabled=start_disabled,
            use_container_width=True,
            type="primary",
        ):
            if selected_robot:
                with st.spinner("Starting session..."):
                    # Create custom teleop config with user inputs
                    teleop_config = TeleopClientConfig(
                        host_address=host_address,
                        robot_interface=True,
                        input_device=selected_input.lower().replace(" ", "_"),
                    )

                    success, msg = orchestrator.start_session(
                        composed_robot=selected_robot,
                        laterality=selected_laterality,
                        teleop_config=teleop_config,
                    )
                    if success:
                        st.success(msg)
                    else:
                        st.error(msg)
                st.rerun()

    with button_col2:
        # Stop button - disabled if not running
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

    # Future: Add more status indicators
    st.divider()
    st.caption("Tip: Use the VR headset to control the robot hands")

# Footer
st.divider()
st.caption("BEAVR Control Center v0.2.1 | [Documentation](https://github.com/ARCLab-MIT/beavr)")
