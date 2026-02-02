import atexit
import subprocess

import streamlit as st

from beavr_desktop.session.manager import ProcessManager
from beavr_desktop.session.orchestrator import SessionOrchestrator

# Track if atexit handler has been registered (global, not session-specific)
_atexit_registered = False


def _cleanup_livekit():
    """Cleanup function called on app exit to stop LiveKit container (non-blocking)."""
    try:
        # Get container IDs with 'livekit' in name
        result = subprocess.run(
            ["docker", "ps", "--filter", "name=livekit", "--format", "{{.ID}}"],
            capture_output=True, text=True
        )
        container_ids = result.stdout.strip().split("\n")
        for cid in container_ids:
            if cid:
                # Fire and forget - don't wait for container to stop
                subprocess.Popen(
                    ["docker", "stop", "-t", "1", cid],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
    except Exception:
        pass  # Silently ignore errors during cleanup


def init_session_state():
    """Initialize persistent session state."""
    global _atexit_registered

    if "process_manager" not in st.session_state:
        st.session_state.process_manager = ProcessManager()

    if "orchestrator" not in st.session_state:
        st.session_state.orchestrator = SessionOrchestrator(st.session_state.process_manager)

        # Register atexit handler once (on first orchestrator creation)
        if not _atexit_registered:
            atexit.register(_cleanup_livekit)
            _atexit_registered = True

    # Check for orphaned session from previous run (once per Streamlit session)
    if "orphan_checked" not in st.session_state:
        orphan = ProcessManager.detect_orphan_session()
        st.session_state.orphan_session = orphan
        st.session_state.orphan_checked = True

    if "hub_validated" not in st.session_state:
        st.session_state.hub_validated = False

    if "hub_validation_message" not in st.session_state:
        st.session_state.hub_validation_message = ""

    if "last_scene" not in st.session_state:
        st.session_state.last_scene = None


def get_orchestrator() -> SessionOrchestrator:
    """Get the SessionOrchestrator from session state."""
    return st.session_state.orchestrator


def get_process_manager() -> ProcessManager:
    """Get the ProcessManager from session state."""
    return st.session_state.process_manager
