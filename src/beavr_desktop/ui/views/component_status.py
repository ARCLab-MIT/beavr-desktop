import subprocess

import streamlit as st


def render_component_status(status, enable_streaming):
    """Render status indicators for various system components."""
    st.header("📡 Component Status")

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
        livekit_running = "livekit" in docker_check.stdout
        lk_status = "Running" if livekit_running else "Stopped"
        lk_color = "green" if livekit_running else "red"
        st.markdown(f"LiveKit Server: :{lk_color}[{lk_status}]")

        if not livekit_running and enable_streaming:
            st.warning("⚠️ LiveKit Docker is not running. It will be started upon session launch.")
    except Exception:
        st.error("Failed to check Docker status. Ensure Docker is installed and running.")

    st.divider()
    st.caption("Tip: Use the VR headset to control the robot hands")
