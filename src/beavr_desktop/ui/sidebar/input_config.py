import streamlit as st
from beavr_configs.teleop.defaults import DEFAULT_TELEOP_HOST


def render_input_config():
    """Render input-related settings in sidebar."""
    st.divider()
    st.subheader("🎮 Input Configuration")
    st.caption("Input devices are configured per-robot above. YAML defaults are shown in tooltips.")

    teleop_host = st.text_input(
        "Teleop Host",
        value=DEFAULT_TELEOP_HOST,
        help=f"Auto-detected: {DEFAULT_TELEOP_HOST}. Override if needed for VR headset connection.",
    )
    st.caption(f"🔍 Auto-detected IP: `{DEFAULT_TELEOP_HOST}`")
    return teleop_host
