from datetime import datetime
from pathlib import Path

import streamlit as st


def render_recording_config(hardware_mode: bool = False):
    """Render recording-related settings in sidebar.

    Note: Recording works in both simulation and hardware modes.
    It captures joint positions and camera frames.
    """
    st.divider()
    st.subheader(" Recording Configuration")

    datasets_dir = Path("./datasets")
    available_datasets = []
    if datasets_dir.exists():
        available_datasets = sorted(
            [d.name for d in datasets_dir.iterdir() if d.is_dir() and (d / "meta" / "info.json").exists()],
            reverse=True,
        )

    enable_recording = st.toggle("Enable Recording", value=False)
    auto_next_episode = st.toggle(
        "Auto Next Episode",
        value=True,
        help="Automatically start the next episode after success or timeout",
    )
    countdown_break = st.slider(
        "Countdown Break (s)",
        min_value=0,
        max_value=10,
        value=3,
        help="Seconds to wait before recording starts",
    )
    max_episodes = st.number_input(
        "Max Episodes",
        min_value=0,
        value=0,
        help="Stop recording automatically after this many successful episodes (0 = no limit)",
    )
    st.session_state["countdown_break"] = countdown_break

    resume_recording = st.toggle(
        "Resume from Existing Dataset",
        value=False,
        disabled=not enable_recording,
        help="Continue adding episodes to an existing dataset instead of creating a new one",
    )

    resume_dataset_path = None
    resume_repo_id = st.session_state.get("resume_repo_id", "")
    resume_source = None

    if resume_recording and enable_recording:
        resume_source = st.radio(
            "Resume Source",
            ["Local", "HF Hub"],
            horizontal=True,
            index=0,
            help="Choose whether to resume from a local directory or a repository on Hugging Face Hub",
        )

        if resume_source == "Local":
            if available_datasets:
                resume_dataset = st.selectbox(
                    "Local Dataset to Resume",
                    available_datasets,
                    index=0,
                    help="Select a locally recorded dataset to continue recording to",
                )
                resume_dataset_path = str(datasets_dir / resume_dataset)
                st.caption(f"📂 Will resume recording to: `{resume_dataset_path}`")
            else:
                st.warning("No existing datasets found in ./datasets/")
        else:  # HF Hub
            vcol1, vcol2 = st.columns([3, 1])
            with vcol1:
                resume_repo_id = st.text_input(
                    "HF Repo ID to Resume",
                    value=resume_repo_id,
                    placeholder="username/dataset-name",
                    help="Enter the repository ID from Hugging Face Hub to download and resume",
                )
            with vcol2:
                if st.button("Download Check", key="validate_resume", disabled=not resume_repo_id):
                    with st.spinner("Checking..."):
                        from huggingface_hub import HfApi

                        api = HfApi()
                        try:
                            api.repo_info(resume_repo_id, repo_type="dataset")
                            st.toast(f"✅ Found {resume_repo_id} on Hub")
                        except Exception as e:
                            st.error(f"❌ Not found: {e}")

            st.session_state["resume_repo_id"] = resume_repo_id
            if resume_repo_id:
                hub_dir_name = resume_repo_id.replace("/", "_")
                resume_dataset_path = str(datasets_dir / hub_dir_name)
                st.caption(f"📂 Repository will be cached/resumed at: `{resume_dataset_path}`")

    if not resume_recording:
        now = datetime.now()
        formatted_datetime = now.strftime("%Y-%m-%d-%H_%M_%S")
        dataset_dir = st.text_input(
            "Dataset Directory",
            value=f"./datasets/teleop_data_{formatted_datetime}",
            disabled=not enable_recording,
            help="Directory where LeRobot dataset will be stored",
        )
    else:
        dataset_dir = None

    if enable_recording:
        st.session_state["current_dataset_dir"] = resume_dataset_path if resume_recording else dataset_dir

    return {
        "enable_recording": enable_recording,
        "auto_next_episode": auto_next_episode,
        "countdown_break": countdown_break,
        "max_episodes": max_episodes,
        "resume_recording": resume_recording,
        "resume_dataset_path": resume_dataset_path,
        "resume_repo_id": resume_repo_id,
        "resume_source": resume_source,
        "dataset_dir": dataset_dir,
        "available_datasets": available_datasets,
        "datasets_dir": datasets_dir,
    }
