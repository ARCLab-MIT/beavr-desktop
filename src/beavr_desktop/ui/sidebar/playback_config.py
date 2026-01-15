import json
from pathlib import Path

import streamlit as st

from beavr_desktop.session.orchestrator import SessionState


def render_playback_config(status, available_datasets, datasets_dir):
    """Render episode playback settings in sidebar."""
    st.divider()
    st.subheader("▶️ Episode Playback")

    if available_datasets:
        playback_dataset = st.selectbox(
            "Dataset",
            available_datasets,
            index=0,
            help="Select a recorded dataset to play back",
            disabled=status.state != SessionState.RUNNING,
        )

        playback_dataset_path = str(datasets_dir / playback_dataset) if playback_dataset else ""
        total_episodes = 0
        dataset_fps = 30
        if playback_dataset_path:
            try:
                meta_path = Path(playback_dataset_path) / "meta" / "info.json"
                if meta_path.exists():
                    with open(meta_path) as f:
                        meta = json.load(f)
                    total_episodes = meta.get("total_episodes", 0)
                    dataset_fps = meta.get("fps", 30)
            except Exception:
                pass

        if total_episodes > 0:
            playback_episode = st.number_input(
                "Episode",
                min_value=0,
                max_value=total_episodes - 1,
                value=0,
                help=f"Dataset has {total_episodes} episodes @ {dataset_fps} fps",
                disabled=status.state != SessionState.RUNNING,
            )
            st.session_state["playback_dataset_path"] = playback_dataset_path
            st.session_state["playback_episode"] = playback_episode
        else:
            st.caption("No episodes found in selected dataset")
    else:
        st.caption("No datasets found in ./datasets/")
        st.caption("Record some episodes first!")
