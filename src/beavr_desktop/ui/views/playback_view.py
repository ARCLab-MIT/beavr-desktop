import json
import time
from pathlib import Path

import streamlit as st

from beavr_desktop.session.orchestrator import SessionState


def _dataset_metadata(dataset_path: str) -> tuple[int, int]:
    """Return (total episodes, fps) for a local LeRobot dataset."""
    meta_path = Path(dataset_path) / "meta" / "info.json"
    if not meta_path.exists():
        return 0, 30
    try:
        with open(meta_path) as f:
            meta = json.load(f)
    except Exception:
        return 0, 30
    return int(meta.get("total_episodes", 0)), int(meta.get("fps", 30))


def render_playback_view(
    orchestrator,
    status,
    available_datasets,
    datasets_dir,
):
    """Render playback controls and status when not in recording mode."""
    if st.session_state.get("recording_session_active") and not st.session_state.get("playback_enabled"):
        return

    st.divider()
    st.subheader("▶️ Episode Playback")

    if status.state == SessionState.RUNNING:
        playback_status = orchestrator.get_playback_status()
        is_playing = playback_status.get("is_playing", False)
        is_paused = playback_status.get("is_paused", False)
    else:
        playback_status = {"is_playing": False}
        is_playing = False
        is_paused = False

    if is_playing:
        current_frame = playback_status.get("current_frame", 0)
        total_frames = playback_status.get("total_frames", 1)
        progress = playback_status.get("progress", 0)
        episode_idx = playback_status.get("episode_index", 0)

        state_label = "Paused" if is_paused else "Playing"
        st.info(f"🎬 {state_label} episode {episode_idx}: frame {current_frame}/{total_frames}")
        st.progress(progress, text=f"Progress: {progress * 100:.1f}%")
        button_label = "▶️ Resume Playback" if is_paused else "⏸️ Pause Playback"
        button_action = orchestrator.resume_playback if is_paused else orchestrator.pause_playback
        control_busy = time.time() < float(st.session_state.get("playback_control_busy_until", 0.0))
        if st.button(button_label, use_container_width=True, disabled=control_busy):
            st.session_state["playback_control_busy_until"] = time.time() + 1.0
            success, msg = button_action()
            if success:
                st.toast(msg)
            else:
                st.error(msg)
            st.rerun()

        time.sleep(0.5)
        st.rerun()
        return

    _, selector_mid, _ = st.columns([1, 3, 1])
    with selector_mid:
        st.toggle(
            "Run playback on Start Session",
            key="playback_enabled",
            disabled=status.state == SessionState.RUNNING,
            help="Start Session will launch the selected dataset episode without requiring VR.",
        )

        if not available_datasets:
            st.caption("No datasets found in ./datasets/")
            st.caption("Record some episodes first.")
            return

        playback_dataset = st.selectbox(
            "Dataset",
            available_datasets,
            index=0,
            help="Select a recorded dataset to replay through the active teleop session",
            key="playback_dataset_select",
        )
        playback_dataset_path = str(datasets_dir / playback_dataset) if playback_dataset else ""
        total_episodes, dataset_fps = _dataset_metadata(playback_dataset_path)

        if total_episodes > 0:
            episode_default = min(
                int(st.session_state.get("playback_episode_select", 0)),
                total_episodes - 1,
            )
            st.number_input(
                "Episode",
                min_value=0,
                max_value=total_episodes - 1,
                value=episode_default,
                help=f"Dataset has {total_episodes} episodes @ {dataset_fps} fps",
                key="playback_episode_select",
            )
        else:
            st.caption("No episodes found in selected dataset")

        if status.state != SessionState.RUNNING:
            st.caption("Enable playback here, then press Start Session.")
        else:
            st.caption("Pause playback here, or stop the whole session from Session Control.")
