import streamlit as st
from beavr_configs.network import get_tailscale_ipv4
from beavr_configs.teleop.defaults import DEFAULT_TELEOP_HOST
from beavr_configs.teleop.schemas import FingerCurlCorrectionConfig


def _kalman_enabled_for_remote_mode(remote_mode: bool) -> bool:
    """Preserve dropout prediction for remote hand-only desktop sessions.

    Arm sessions disable detector-side prediction in the teleop component builder
    because their continuous SE(3) reference already reconstructs packet gaps.
    """
    return remote_mode


def _finger_curl_correction_config(
    enabled: bool,
) -> FingerCurlCorrectionConfig | None:
    if not enabled:
        return None
    return FingerCurlCorrectionConfig(
        fingers=["thumb", "index", "middle", "ring"],
        weight=1.0,
        more_closed_only=True,
    )


def render_input_config() -> tuple[str, bool, FingerCurlCorrectionConfig | None]:
    """Render input-related settings in sidebar."""
    st.divider()
    st.subheader("🎮 Input Configuration")
    st.caption("Input devices are configured per-robot above. YAML defaults are shown in tooltips.")

    remote_mode = st.toggle(
        "Remote Mode (WiFi / Cross-Network)",
        value=False,
        help="Use Tailscale VPN IP instead of local LAN IP. Requires Tailscale installed and running on this machine and the Quest.",
    )
    finger_curl_correction = _finger_curl_correction_config(
        st.toggle(
            "Camera finger correction (experimental)",
            value=False,
            help="Use live camera finger curls to correct the right-hand Quest input.",
        )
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

    return teleop_host, remote_mode, finger_curl_correction
