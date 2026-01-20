from pathlib import Path

import streamlit as st


def render_hub_dialog(orchestrator):
    """Render the push to Hub dialog after recording."""
    if st.session_state.get("show_push_dialog"):
        st.divider()
        st.subheader("☁️ Push Dataset to Hugging Face Hub")

        configured_repo_id = st.session_state.get("hf_repo_id", "")
        current_dataset = st.session_state.get("current_dataset_dir", "")
        dataset_name = Path(current_dataset).name if current_dataset else "Unknown"

        if configured_repo_id:
            st.info(f"**Dataset:** `{dataset_name}`\n\n**Target Repository:** `{configured_repo_id}`")

            push_col1, push_col2 = st.columns([1, 1])
            with push_col1:
                if st.button("🚀 Push to Hub", use_container_width=True, type="primary"):
                    st.session_state["dataset_pushing"] = True
                    st.session_state["push_error"] = None
                    st.rerun()

            with push_col2:
                if st.button("❌ Skip", use_container_width=True):
                    st.session_state["show_push_dialog"] = False
                    st.rerun()

            if st.session_state.get("dataset_pushing"):
                with st.spinner(f"Pushing {dataset_name} to {configured_repo_id}..."):
                    success, msg = orchestrator.push_to_hub()
                    st.session_state["dataset_pushing"] = False
                    if success:
                        st.success(f"🎉 Successfully pushed to Hub!\n\n{msg}")
                        st.session_state["show_push_dialog"] = False
                    else:
                        st.session_state["push_error"] = msg
                st.rerun()

            if st.session_state.get("push_error"):
                st.error(f"❌ Push failed:\n\n```\n{st.session_state['push_error']}\n```")
                if st.button("Retry"):
                    st.session_state["push_error"] = None
                    st.session_state["dataset_pushing"] = True
                    st.rerun()
        else:
            st.warning("No Hub repository was configured. Dataset saved locally only.")
            st.caption(f"Dataset location: `{current_dataset}`")
            if st.button("Close"):
                st.session_state["show_push_dialog"] = False
                st.rerun()
