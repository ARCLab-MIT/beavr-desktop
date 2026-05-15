import subprocess

import streamlit as st


def render_component_status(status, enable_streaming, hardware_mode: bool = False, orchestrator=None):
    """Render status indicators for various system components.

    Args:
        status: Session status object
        enable_streaming: Whether streaming is enabled
        hardware_mode: Whether hardware mode is active
    """
    st.header("📡 Component Status")

    # Only show Simulation Server status in sim mode
    if not hardware_mode:
        sim_status = "Running" if status.sim_running else "Stopped"
        sim_color = "green" if status.sim_running else "gray"
        st.markdown(f"Simulation Server: :{sim_color}[{sim_status}]")

    teleop_status = "Running" if status.teleop_running else "Stopped"
    teleop_color = "green" if status.teleop_running else "gray"
    st.markdown(f"Teleop Client: :{teleop_color}[{teleop_status}]")

    try:
        docker_check = subprocess.run(
            ["docker", "ps", "--filter", "name=livekit", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
        )
        livekit_running = "livekit" in docker_check.stdout.lower()
        lk_status = "Running" if livekit_running else "Stopped"
        lk_color = "green" if livekit_running else "red" if enable_streaming else "gray"
        st.markdown(f"LiveKit Server: :{lk_color}[{lk_status}]")

        if not livekit_running and enable_streaming:
            st.warning("⚠️ LiveKit Docker is not running. It will be started when camera streaming starts.")
    except Exception:
        st.error("Failed to check Docker status. Ensure Docker is installed and running.")

    if hardware_mode and orchestrator is not None:
        for stream in orchestrator.hardware_camera_stream_statuses():
            color = "green" if stream.running else "red"
            stream_status = f"{stream.fps:.1f} fps" if stream.running else stream.last_error or "not running"
            st.markdown(f"{stream.label}: :{color}[{stream_status}]")

    st.divider()
    st.caption("Tip: Use the VR headset to control the robot hands")
