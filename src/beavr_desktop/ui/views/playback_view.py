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
    hardware_mode: bool = False,
):
    """Render playback controls and status when not in recording mode."""
    if st.session_state.get("recording_session_active"):
        return

    st.divider()
    can_stop_playback = status.state == SessionState.RUNNING and not hardware_mode

    title_col, stop_col = st.columns([3, 1])
    with title_col:
        st.subheader("▶️ Episode Playback")
    with stop_col:
        if st.button(
            "⏹️ Stop Playback",
            use_container_width=True,
            disabled=not can_stop_playback,
            key="playback_stop",
        ):
            success, msg = orchestrator.stop_playback()
            if success:
                st.toast("Playback stopped")
            else:
                st.error(msg)
            st.rerun()

    if status.state == SessionState.RUNNING:
        playback_status = orchestrator.get_playback_status()
        is_playing = playback_status.get("is_playing", False)
    else:
        playback_status = {"is_playing": False}
        is_playing = False

    if is_playing:
        current_frame = playback_status.get("current_frame", 0)
        total_frames = playback_status.get("total_frames", 1)
        progress = playback_status.get("progress", 0)
        episode_idx = playback_status.get("episode_index", 0)

        st.info(f"🎬 Playing episode {episode_idx}: frame {current_frame}/{total_frames}")
        st.progress(progress, text=f"Progress: {progress * 100:.1f}%")

        time.sleep(0.5)
        st.rerun()
        return

    _, selector_mid, _ = st.columns([1, 3, 1])
    with selector_mid:
        if not available_datasets:
            st.caption("No datasets found in ./datasets/")
            st.caption("Record some episodes first.")
            return

        playback_dataset = st.selectbox(
            "Dataset",
            available_datasets,
            index=0,
            help="Select a recorded dataset to play back in simulation",
            key="playback_dataset_select",
        )
        playback_dataset_path = str(datasets_dir / playback_dataset) if playback_dataset else ""
        total_episodes, dataset_fps = _dataset_metadata(playback_dataset_path)

        if total_episodes > 0:
            episode_default = min(
                int(st.session_state.get("playback_episode", 0)),
                total_episodes - 1,
            )
            playback_episode = st.number_input(
                "Episode",
                min_value=0,
                max_value=total_episodes - 1,
                value=episode_default,
                help=f"Dataset has {total_episodes} episodes @ {dataset_fps} fps",
                key="playback_episode_select",
            )
            st.session_state["playback_dataset_path"] = playback_dataset_path
            st.session_state["playback_episode"] = int(playback_episode)
        else:
            playback_episode = 0
            st.session_state["playback_dataset_path"] = ""
            st.session_state["playback_episode"] = 0
            st.caption("No episodes found in selected dataset")

        if hardware_mode:
            st.caption(
                "Episode playback runs in simulation. Switch to Simulation and start a session to play this dataset."
            )
        elif status.state != SessionState.RUNNING:
            st.caption("Select Dataset Playback in Input Source, then press Start Session.")
        else:
            st.caption("Selected episode is used when starting a Dataset Playback session.")
