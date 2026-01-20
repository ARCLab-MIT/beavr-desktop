import streamlit as st

from beavr_desktop.session.manager import ProcessManager
from beavr_desktop.session.orchestrator import SessionOrchestrator


def init_session_state():
    """Initialize persistent session state."""
    if "process_manager" not in st.session_state:
        st.session_state.process_manager = ProcessManager()

    if "orchestrator" not in st.session_state:
        st.session_state.orchestrator = SessionOrchestrator(st.session_state.process_manager)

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
