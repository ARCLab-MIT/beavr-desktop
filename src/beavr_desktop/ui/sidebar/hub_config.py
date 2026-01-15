import streamlit as st

from beavr_desktop.session.orchestrator import SessionState


def render_hub_config(status, enable_recording):
    """Render Hugging Face Hub settings in sidebar."""
    st.divider()
    st.subheader("☁️ Hugging Face Hub")
    push_to_hub_enabled = st.toggle(
        "Push to Hub after recording",
        value=False,
        disabled=not enable_recording,
        help="Dataset will be pushed to HF Hub after recording stops",
    )

    hf_repo_id = st.session_state.get("hf_repo_id", "")
    if push_to_hub_enabled:
        vcol1, vcol2 = st.columns([3, 1])
        with vcol1:
            hf_repo_id = st.text_input(
                "HF Repo ID",
                value=hf_repo_id,
                placeholder="username/dataset-name",
                help="Hugging Face repository ID to push to",
                disabled=status.state == SessionState.RUNNING,
            )
        with vcol2:
            if st.button(
                "Validate",
                disabled=not hf_repo_id or status.state == SessionState.RUNNING,
            ):
                with st.spinner("Validating..."):
                    from beavr_sim.recording.dataset_recorder import DatasetRecorder

                    success, msg = DatasetRecorder.validate_hub_access(hf_repo_id)
                    st.session_state["hub_validated"] = success
                    st.session_state["hub_validation_message"] = msg
                st.rerun()

        st.session_state["hf_repo_id"] = hf_repo_id
        st.session_state["push_to_hub_enabled"] = True

        if st.session_state.get("hub_validated"):
            st.success(st.session_state.get("hub_validation_message"))
        elif st.session_state.get("hub_validation_message"):
            st.error(st.session_state.get("hub_validation_message"))

        if not st.session_state.get("hub_validated") and hf_repo_id:
            st.caption("⚠️ Click Validate before starting the session")
    else:
        st.session_state["push_to_hub_enabled"] = False
        st.session_state["hub_validated"] = False
        st.session_state["hub_validation_message"] = ""

    return {
        "push_to_hub_enabled": push_to_hub_enabled,
        "hf_repo_id": hf_repo_id,
    }
