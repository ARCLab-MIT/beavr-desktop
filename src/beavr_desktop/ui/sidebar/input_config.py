import streamlit as st
from beavr_configs.network import get_tailscale_ipv4
from beavr_configs.teleop.defaults import DEFAULT_TELEOP_HOST


def render_input_config():
    """Render input-related settings in sidebar."""
    st.divider()
    st.subheader("🎮 Input Configuration")
    st.caption("Input devices are configured per-robot above. YAML defaults are shown in tooltips.")

    remote_mode = st.toggle(
        "Remote Mode (WiFi / Cross-Network)",
        value=False,
        help="Use Tailscale VPN IP instead of local LAN IP. Requires Tailscale installed and running on this machine and the Quest.",
    )

    if remote_mode:
        tailscale_ip = get_tailscale_ipv4()
        if tailscale_ip:
            st.text_input(
                "Teleop Host (Tailscale)",
                value=tailscale_ip,
                disabled=True,
                help="Tailscale VPN IP — type this into your Quest.",
            )
            teleop_host = tailscale_ip
        else:
            st.error("Tailscale not running. Run `tailscale up` on this machine first.")
            teleop_host = DEFAULT_TELEOP_HOST
    else:
        teleop_host = st.text_input(
            "Teleop Host",
            value=DEFAULT_TELEOP_HOST,
            help=f"Auto-detected: {DEFAULT_TELEOP_HOST}. Override if needed for VR headset connection.",
        )
        st.caption(f"Auto-detected LAN IP: `{DEFAULT_TELEOP_HOST}`")

    st.divider()
    input_source = st.radio(
        "Input Source",
        options=["VR Headset", "Dataset Playback (no VR)"],
        horizontal=True,
        help="'Dataset Playback' skips VRDetector and plays the episode selected in the main playback panel.",
    )
    replay_mode = input_source == "Dataset Playback (no VR)"

    return teleop_host, remote_mode, replay_mode
