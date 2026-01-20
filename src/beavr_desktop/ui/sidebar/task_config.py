import streamlit as st
from beavr_configs.sim.protocol import SceneId
from beavr_configs.sim.scenes import list_available_scenes as list_scenes


def render_task_config():
    """Render task selection in sidebar."""
    available_scenes = list_scenes()
    selected_scene_str = st.selectbox(
        "🎯 Active Task",
        available_scenes,
        index=0,
        format_func=lambda x: x.replace("_", " ").title(),
        help="Select the environment and task rules to load",
    )
    selected_scene = SceneId(selected_scene_str)
    return selected_scene
