import time

import streamlit as st

from beavr_desktop.session.orchestrator import SessionState


def render_playback_view(orchestrator, status):
    """Render playback controls and status when not in recording mode."""
    if status.state == SessionState.RUNNING and not st.session_state.get("recording_session_active"):
        st.divider()
        st.subheader("▶️ Episode Playback")

        playback_status = orchestrator.get_playback_status()
        is_playing = playback_status.get("is_playing", False)

        if is_playing:
            current_frame = playback_status.get("current_frame", 0)
            total_frames = playback_status.get("total_frames", 1)
            progress = playback_status.get("progress", 0)
            episode_idx = playback_status.get("episode_index", 0)

            st.info(f"🎬 Playing episode {episode_idx}: frame {current_frame}/{total_frames}")
            st.progress(progress, text=f"Progress: {progress * 100:.1f}%")

            if st.button("⏹️ Stop Playback", use_container_width=True):
                success, msg = orchestrator.stop_playback()
                if success:
                    st.toast("Playback stopped")
                else:
                    st.error(msg)
                st.rerun()

            time.sleep(0.5)
            st.rerun()
        else:
            playback_dataset_path = st.session_state.get("playback_dataset_path", "")
            playback_episode = st.session_state.get("playback_episode", 0)

            if playback_dataset_path:
                st.caption(f"Dataset: `{playback_dataset_path}`")
                st.caption(f"Episode: {playback_episode}")

                if st.button("▶️ Start Playback", use_container_width=True, type="primary"):
                    with st.spinner("Loading episode..."):
                        success, msg = orchestrator.start_playback(playback_dataset_path, playback_episode)
                    if success:
                        st.toast(msg)
                    else:
                        st.error(msg)
                    st.rerun()
            else:
                st.caption("Select a dataset and episode in the sidebar to enable playback")
