import logging

import streamlit as st
from beavr_configs.robots import get_available_robots, load_robot_config
from beavr_configs.sim.scenes import load_scene_yaml

logger = logging.getLogger(__name__)


def get_robot_default_input_device(robot_name: str | None) -> str:
    """Get the default input device from a robot's YAML config."""
    if not robot_name:
        return "None"
    try:
        cfg = load_robot_config(robot_name)
        if cfg.input_device:
            return f"{cfg.input_device.value.replace('_', ' ').title()} (YAML)"
        return "VR (default)"
    except Exception:
        return "VR (default)"


def render_robot_config(selected_scene):
    """Render robot selection and input device configuration in sidebar."""
    all_robots = get_available_robots()
    available_mobiles = [r for r in all_robots if r.startswith("mobile_")]
    available_arms = [r for r in all_robots if r.startswith("arm_")]
    available_hands = [r for r in all_robots if r.startswith("hand_") or r.startswith("gripper_")]

    mobile_options = ["None"] + available_mobiles
    arm_options = ["None"] + available_arms
    hand_options = ["None"] + available_hands

    # Handle automatic defaulting when scene changes
    if selected_scene and st.session_state.get("last_scene") != selected_scene:
        try:
            scene_yaml = load_scene_yaml(selected_scene)
            scene_robots = scene_yaml.get("robots", [])

            default_mobile = "None"
            default_arm = None
            default_hand = "None"

            for rob in scene_robots:
                cfg = rob.get("config")
                if cfg in available_mobiles:
                    default_mobile = cfg
                elif cfg in available_arms:
                    default_arm = cfg
                elif cfg in available_hands:
                    default_hand = cfg

            if default_mobile in mobile_options:
                st.session_state.selected_mobile_idx = mobile_options.index(default_mobile)
            else:
                st.session_state.selected_mobile_idx = 0

            if default_arm and default_arm in arm_options:
                st.session_state.selected_arm_idx = arm_options.index(default_arm)
            else:
                st.session_state.selected_arm_idx = 0

            if default_hand in hand_options:
                st.session_state.selected_hand_idx = hand_options.index(default_hand)
            else:
                st.session_state.selected_hand_idx = 0

        except Exception as e:
            logger.error(f"Failed to load scene defaults: {e}")
            st.session_state.selected_arm_idx = 0
            st.session_state.selected_hand_idx = 0

        st.session_state.last_scene = selected_scene

    input_device_options = ["Use YAML Default", "VR Headset", "Keyboard", "None"]

    st.markdown("**🏎️ Mobile Base**")
    mob_col1, mob_col2 = st.columns([2, 1])
    with mob_col1:
        selected_mobile_raw = st.selectbox(
            "Robot",
            mobile_options,
            index=st.session_state.get("selected_mobile_idx", 0),
            help="Select the mobile base to use",
            key="mobile_selector_comp",
            label_visibility="collapsed",
            on_change=lambda: st.session_state.update(
                {"selected_mobile_idx": mobile_options.index(st.session_state.mobile_selector_comp)}
            ),
        )
    selected_mobile = None if selected_mobile_raw == "None" else selected_mobile_raw
    with mob_col2:
        mobile_yaml_default = get_robot_default_input_device(selected_mobile)
        mobile_input = st.selectbox(
            "Input",
            input_device_options,
            index=0,
            help=f"YAML default: {mobile_yaml_default}",
            key="mobile_input_selector",
            label_visibility="collapsed",
            disabled=selected_mobile is None,
        )

    st.markdown("**🦾 Arm**")
    arm_col1, arm_col2 = st.columns([2, 1])
    with arm_col1:
        selected_arm_raw = st.selectbox(
            "Robot",
            arm_options,
            index=st.session_state.get("selected_arm_idx", 0),
            help="Select the robot arm to use, or None for hand-only",
            key="arm_selector_comp",
            label_visibility="collapsed",
            on_change=lambda: st.session_state.update(
                {"selected_arm_idx": arm_options.index(st.session_state.arm_selector_comp)}
            ),
        )
    selected_arm = None if selected_arm_raw == "None" else selected_arm_raw
    with arm_col2:
        arm_yaml_default = get_robot_default_input_device(selected_arm)
        arm_input = st.selectbox(
            "Input",
            input_device_options,
            index=0,
            help=f"YAML default: {arm_yaml_default}",
            key="arm_input_selector",
            label_visibility="collapsed",
            disabled=selected_arm is None,
        )

    st.markdown("**🤚 Hand / Gripper**")
    hand_col1, hand_col2 = st.columns([2, 1])
    with hand_col1:
        selected_hand_raw = st.selectbox(
            "Robot",
            hand_options,
            index=st.session_state.get("selected_hand_idx", 0),
            help="Select the end effector (hand or gripper), or None for arm-only",
            key="hand_selector_comp",
            label_visibility="collapsed",
            on_change=lambda: st.session_state.update(
                {"selected_hand_idx": hand_options.index(st.session_state.hand_selector_comp)}
            ),
        )
    selected_hand = None if selected_hand_raw == "None" else selected_hand_raw
    with hand_col2:
        hand_yaml_default = get_robot_default_input_device(selected_hand)
        hand_input = st.selectbox(
            "Input",
            input_device_options,
            index=0,
            help=f"YAML default: {hand_yaml_default}",
            key="hand_input_selector",
            label_visibility="collapsed",
            disabled=selected_hand is None,
        )

    robot_names = []
    if selected_mobile:
        robot_names.append(selected_mobile)
    if selected_arm:
        robot_names.append(selected_arm)
    if selected_hand:
        robot_names.append(selected_hand)

    # Show selected configuration with input devices
    with st.expander("Robot Details", expanded=False):
        if selected_mobile:
            st.text(
                f"Mobile Base: {selected_mobile} → {mobile_yaml_default if mobile_input == 'Use YAML Default' else mobile_input}"
            )
        if selected_arm:
            st.text(
                f"Arm: {selected_arm} → {arm_yaml_default if arm_input == 'Use YAML Default' else arm_input}"
            )
        if selected_hand:
            st.text(
                f"Hand/Gripper: {selected_hand} → {hand_yaml_default if hand_input == 'Use YAML Default' else hand_input}"
            )

    from beavr_configs.core.enums import HandSide

    laterality_options = [v.name for v in HandSide]
    default_idx = HandSide.right
    selected_laterality_str = st.selectbox(
        "🖐️ Laterality",
        laterality_options,
        index=default_idx,
        help="Which hand(s) to use for teleoperation",
    )
    selected_laterality = HandSide[selected_laterality_str]

    return {
        "robot_names": robot_names,
        "selected_mobile": selected_mobile,
        "selected_arm": selected_arm,
        "selected_hand": selected_hand,
        "mobile_input": mobile_input,
        "arm_input": arm_input,
        "hand_input": hand_input,
        "mobile_yaml_default": mobile_yaml_default,
        "arm_yaml_default": arm_yaml_default,
        "hand_yaml_default": hand_yaml_default,
        "selected_laterality": selected_laterality,
    }
