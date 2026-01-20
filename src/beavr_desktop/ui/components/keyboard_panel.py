"""Keyboard control panel for Streamlit UI.

This module provides the Streamlit-specific UI component for keyboard teleop.
It renders a visual keyboard control panel with clickable buttons and captures
keyboard events via JavaScript when the component has focus.

The UI calls into WebKeyboardBroadcaster (framework-agnostic business logic)
to actually broadcast the keyboard state to the teleop system.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

import streamlit as st
import streamlit.components.v1 as components

if TYPE_CHECKING:
    from beavr_desktop.input.web_keyboard_broadcaster import WebKeyboardBroadcaster

logger = logging.getLogger(__name__)

# Path to the frontend directory
_frontend_dir = os.path.join(os.path.dirname(__file__), "frontend")
_index_path = os.path.join(_frontend_dir, "index.html")


def render_keyboard_panel(
    broadcaster: WebKeyboardBroadcaster | None = None,
    key: str = "keyboard_panel",
) -> None:
    """Render the keyboard control panel in Streamlit.

    This displays a visual keyboard control panel using a standard HTML component.
    The component communicates directly with the WebKeyboardBroadcaster's
    HTTP bridge, bypassing Streamlit's custom component registry.
    """
    if not os.path.exists(_index_path):
        st.error(f"Keyboard panel HTML not found at {_index_path}")
        return

    with open(_index_path) as f:
        html_content = f.read()

    # Render as standard HTML component (verified to work in user environment)
    components.html(html_content, height=280)


def get_broadcaster_from_session() -> WebKeyboardBroadcaster | None:
    """Get the WebKeyboardBroadcaster from Streamlit session state.

    Returns:
        The broadcaster if it exists and is running, None otherwise.
    """
    return st.session_state.get("keyboard_broadcaster")


def init_broadcaster_in_session(host: str = "0.0.0.0", port: int = 8089) -> WebKeyboardBroadcaster:
    """Initialize and store a WebKeyboardBroadcaster in session state.

    This ensures only one broadcaster exists per Streamlit session.

    Args:
        host: Host address for ZMQ connection
        port: Port for ZMQ connection

    Returns:
        The initialized (and started) broadcaster
    """
    from beavr_desktop.input.web_keyboard_broadcaster import WebKeyboardBroadcaster

    if "keyboard_broadcaster" not in st.session_state:
        broadcaster = WebKeyboardBroadcaster(host=host, port=port)
        broadcaster.start()
        st.session_state["keyboard_broadcaster"] = broadcaster
        logger.info("Initialized WebKeyboardBroadcaster in session state")

    return st.session_state["keyboard_broadcaster"]


def cleanup_broadcaster_in_session() -> None:
    """Stop and remove the broadcaster from session state."""
    broadcaster = st.session_state.get("keyboard_broadcaster")
    if broadcaster:
        broadcaster.stop()
        del st.session_state["keyboard_broadcaster"]
        logger.info("Cleaned up WebKeyboardBroadcaster from session state")
