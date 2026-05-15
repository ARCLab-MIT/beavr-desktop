"""BEAVR Control Center - Main Streamlit Application (Modularized)."""

import logging

import streamlit as st

from beavr_desktop.ui.sidebar.hub_config import render_hub_config
from beavr_desktop.ui.sidebar.input_config import render_input_config
from beavr_desktop.ui.sidebar.playback_config import render_playback_config
from beavr_desktop.ui.sidebar.recording_config import render_recording_config
from beavr_desktop.ui.sidebar.robot_config import render_robot_config
from beavr_desktop.ui.sidebar.streaming_config import render_streaming_config

# Sidebar components
from beavr_desktop.ui.sidebar.task_config import render_task_config
from beavr_desktop.ui.state import get_orchestrator, init_session_state
from beavr_desktop.ui.styles import render_custom_css
from beavr_desktop.ui.views.component_status import render_component_status
from beavr_desktop.ui.views.hub_dialog import render_hub_dialog
from beavr_desktop.ui.views.monitoring import render_monitoring
from beavr_desktop.ui.views.playback_view import render_playback_view
from beavr_desktop.ui.views.recording_view import render_recording_view

# View components
from beavr_desktop.ui.views.session_control import render_session_control
from beavr_desktop.ui.views.streaming_view import render_streaming_view

logger = logging.getLogger(__name__)
logging.getLogger("PIL").setLevel(logging.WARNING)

# Page config
st.set_page_config(
    page_title="BEAVR Control Center",
    page_icon="🦫",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Initialize styles and state
render_custom_css()
init_session_state()

orchestrator = get_orchestrator()
status = orchestrator.status

# Header
st.title("🦫 BEAVR Control Center")
st.caption("Simulation & Teleoperation Control")

# Sidebar - Configuration
with st.sidebar:
    st.header("⚙️ Configuration")
    task_data = render_task_config()
    selected_scene = task_data["selected_scene"]
    hardware_mode = task_data["mode"] == "Hardware"
    robot_data = render_robot_config(selected_scene)
    teleop_host, remote_mode, replay_mode = render_input_config()
    streaming_data = render_streaming_config(
        selected_scene,
        hardware_mode=hardware_mode,
        orchestrator=orchestrator,
        livekit_node_ip=teleop_host,
    )
    recording_data = render_recording_config(hardware_mode=hardware_mode)
    hub_data = render_hub_config(status, recording_data["enable_recording"])
    render_playback_config(status, recording_data["available_datasets"], recording_data["datasets_dir"])

# Combine configuration for session control
config_data = {
    **robot_data,
    "teleop_host": teleop_host,
    "remote_mode": remote_mode,
    "replay_mode": replay_mode,
    "selected_scene": selected_scene,
    "hardware_mode": hardware_mode,
    "streaming": streaming_data,
    "recording": recording_data,
    "hub": hub_data,
    # Ensure these are explicitly available if needed by session_control
    "robot_names": robot_data["robot_names"],
    "selected_mobile": robot_data["selected_mobile"],
    "selected_laterality": robot_data["selected_laterality"],
}

# Main content area
col1, col2 = st.columns([2, 1])

with col1:
    render_session_control(orchestrator, status, config_data)
    render_monitoring(orchestrator, status)
    render_streaming_view(orchestrator, status, hardware_mode=hardware_mode)
    render_playback_view(orchestrator, status)

with col2:
    render_component_status(
        status,
        streaming_data["enable_streaming"],
        hardware_mode=hardware_mode,
        orchestrator=orchestrator,
    )

# Recording Overlays/Dialogs
render_recording_view(orchestrator, status)
render_hub_dialog(orchestrator)

# Footer
st.divider()
st.caption("BEAVR Control Center v0.2.1 | [Documentation](https://github.com/ARCLab-MIT/beavr)")
