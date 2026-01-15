import streamlit as st
from beavr_configs.teleop.protocol import DEFAULT_TELEOP_HOST


def render_input_config():
    """Render input-related settings in sidebar."""
    st.divider()
    st.subheader("🎮 Input Configuration")
    st.caption("Input devices are configured per-robot above. YAML defaults are shown in tooltips.")

    teleop_host = st.text_input(
        "Teleop Host",
        value=DEFAULT_TELEOP_HOST,
        help="IP address of this machine (for VR connection)",
    )
    return teleop_host
