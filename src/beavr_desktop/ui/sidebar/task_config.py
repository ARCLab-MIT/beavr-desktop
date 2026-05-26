import streamlit as st
from beavr_configs.sim.protocol import SceneId
from beavr_configs.sim.scenes import list_available_scenes as list_scenes


def render_task_config() -> dict:
    """Render task selection in sidebar.

    Returns:
        dict with keys:
            - mode: "Simulation" or "Hardware"
            - selected_scene: SceneId or None (None for hardware mode)
    """
    # Mode selector (compact)
    mode = st.radio("Mode", ["Simulation", "Hardware"], horizontal=True)

    if mode == "Simulation":
        # Scene selector (only in simulation mode)
        available_scenes = list_scenes()
        default_scene = "scene_shell_game"
        default_index = available_scenes.index(default_scene) if default_scene in available_scenes else 0
        selected_scene_str = st.selectbox(
            "🎯 Active Task",
            available_scenes,
            index=default_index,
            format_func=lambda x: x.replace("_", " ").title(),
            help="Select the environment and task rules to load",
        )
        selected_scene = SceneId(selected_scene_str)
    else:
        # Hardware mode - no scene needed
        selected_scene = None

    return {"mode": mode, "selected_scene": selected_scene}
