import streamlit as st
from beavr_configs.robots import get_robot_adapter_type
from beavr_configs.sim.schemas import SimServerConfig
from beavr_configs.teleop import get_vr_connected
from beavr_configs.teleop.schemas import TeleopClientConfig
from beavr_teleop.teleop.configs.registry import has_hardware_adapter

from beavr_desktop.session.orchestrator import SessionState
from beavr_desktop.ui.components.keyboard_panel import (
    cleanup_broadcaster_in_session,
    init_broadcaster_in_session,
)


def get_unsupported_hardware_robots(robot_names: list[str]) -> list[tuple[str, str]]:
    """Check which robots lack hardware adapter support.

    Dynamically checks against the registered adapters in beavr-teleop.

    Args:
        robot_names: List of robot config names to check

    Returns:
        List of (robot_name, reason) tuples for unsupported robots
    """
    unsupported = []
    for name in robot_names:
        adapter_type = get_robot_adapter_type(name)
        if adapter_type is None:
            unsupported.append((name, "No adapter configured"))
        elif adapter_type in ("sim", "default"):
            unsupported.append((name, "Only supports simulation mode"))
        elif not has_hardware_adapter(adapter_type):
            unsupported.append((name, f"No hardware adapter for '{adapter_type}'"))
    return unsupported


def render_session_control(orchestrator, status, config_data):
    """Render session start/stop controls."""
    st.header("🚀 Session Control")

    # Handle orphaned session from previous run
    orphan = st.session_state.get("orphan_session")
    if orphan and status.state == SessionState.IDLE:
        config = orphan.get("config", {})
        robots = ", ".join(config.get("robot_names", ["unknown"]))
        mode = "Hardware" if config.get("hardware_mode") else "Simulation"
        started = orphan.get("started_at", "unknown time")

        st.warning(f"An existing session is running ({mode} mode: {robots}, started {started})")
        col_reconnect, col_stop = st.columns(2)

        with col_reconnect:
            if st.button("Reconnect", use_container_width=True, type="primary"):
                success, msg = orchestrator.reconnect_to_session(orphan)
                if success:
                    st.success(msg)
                    st.session_state["hardware_mode"] = config.get("hardware_mode", False)
                else:
                    st.error(msg)
                st.session_state.orphan_session = None
                st.rerun()

        with col_stop:
            if st.button("Stop and Start Fresh", use_container_width=True):
                pm = st.session_state.get("process_manager")
                if pm:
                    pm.kill_orphan_processes(orphan)
                st.session_state.orphan_session = None
                st.success("Orphan session stopped")
                st.rerun()

        return  # Don't render normal controls while orphan UI is shown

    # Extract config values first
    arm_input = config_data["arm_input"]
    hand_input = config_data["hand_input"]
    arm_yaml_default = config_data["arm_yaml_default"]
    selected_hand = config_data["selected_hand"]
    hand_yaml_default = config_data["hand_yaml_default"]
    teleop_host = config_data["teleop_host"]
    remote_mode = config_data.get("remote_mode", False)
    robot_names_for_session = config_data["robot_names"]
    hardware_mode = config_data.get("hardware_mode", False)

    start_disabled = status.state not in (SessionState.IDLE, SessionState.ERROR)
    replay_mode = config_data.get("replay_mode", False)
    streaming_cfg = config_data["streaming"]
    playback_cfg = config_data["recording"]
    available_playback_datasets = playback_cfg.get("available_datasets", [])
    datasets_dir = playback_cfg.get("datasets_dir")
    selected_playback_dataset = st.session_state.get("playback_dataset_select")
    if not selected_playback_dataset and available_playback_datasets:
        selected_playback_dataset = available_playback_datasets[0]
    playback_dataset_path = (
        str(datasets_dir / selected_playback_dataset)
        if datasets_dir and selected_playback_dataset
        else st.session_state.get("playback_dataset_path", "")
    )
    playback_episode = int(
        st.session_state.get(
            "playback_episode_select",
            st.session_state.get("playback_episode", 0),
        )
    )
    dataset_playback_mode = replay_mode and not hardware_mode

    # Check if VR is needed (skipped entirely in replay mode)
    needs_vr = not replay_mode and (
        arm_input in ["Use YAML Default", "VR Headset"]
        and "vr" in arm_yaml_default.lower()
        or (
            hand_input in ["Use YAML Default", "VR Headset"]
            and selected_hand
            and "vr" in hand_yaml_default.lower()
        )
    )

    # Check VR status before displaying status line (only when IDLE and VR is needed)
    vr_connected = None
    if needs_vr and status.state == SessionState.IDLE:
        vr_connected = get_vr_connected(teleop_host)

    # Determine status display based on session state AND VR status
    status_colors = {
        SessionState.IDLE: "green",
        SessionState.STARTING_SIM: "orange",
        SessionState.WAITING_FOR_SIM: "orange",
        SessionState.STARTING_TELEOP: "orange",
        SessionState.RUNNING: "green",
        SessionState.STOPPING: "orange",
        SessionState.ERROR: "red",
    }

    # Override status display when VR is needed but not connected
    if needs_vr and status.state == SessionState.IDLE and not vr_connected:
        st.markdown(":orange[Status: Waiting for VR headset]")
    else:
        color = status_colors.get(status.state, "gray")
        st.markdown(f":{color}[Status: {status.message}]")

    # VR status indicator and check button
    if needs_vr and not start_disabled:
        if vr_connected:
            st.markdown(":green[**VR Connected**]")
        else:
            st.markdown(":red[**VR Not Connected**]")
            start_disabled = True
            if st.button("Check Connection", key="check_vr"):
                st.rerun()

    if replay_mode and hardware_mode and not start_disabled:
        st.warning("Dataset playback is only available in Simulation mode.")
        start_disabled = True
    elif dataset_playback_mode and not playback_dataset_path and not start_disabled:
        st.warning("Select a dataset in Episode Playback before starting.")
        start_disabled = True

    if streaming_cfg["enable_streaming"] and not start_disabled:
        if hardware_mode and not streaming_cfg.get("camera_streams"):
            st.warning("Select at least one hardware camera stream before starting.")
            start_disabled = True
        elif not hardware_mode and not streaming_cfg.get("stream_cameras"):
            st.warning("Select at least one simulation camera before starting.")
            start_disabled = True

    if not replay_mode:
        recording_mode = st.radio(
            "Replay Capture",
            options=[
                "Off",
                "Keypoints",
                "Keypoints + Trace",
                "Keypoints + Video",
            ],
            index=0,
            horizontal=True,
            disabled=start_disabled,
            help=(
                "Off: no recording. "
                "Keypoints: save post-filter hand keypoints to /tmp/beavr_keypoints_*.npz. "
                "Trace: also save arm operator command traces to /tmp/beavr_teleop_trace_*.csv. "
                "Keypoints + Video: also record camera stream to /tmp/beavr_video_*.mp4."
            ),
        )
        record_keypoints = recording_mode != "Off"
        record_trace = "Trace" in recording_mode
        record_video = "Video" in recording_mode
    else:
        record_keypoints = False
        record_trace = False
        record_video = False

    button_col1, button_col2 = st.columns(2)

    with button_col1:
        if st.button(
            "Start Session",
            disabled=start_disabled,
            use_container_width=True,
            type="primary",
        ):
            if robot_names_for_session:
                # Validate hardware support before starting
                if hardware_mode:
                    unsupported = get_unsupported_hardware_robots(robot_names_for_session)
                    if unsupported:
                        for robot_name, reason in unsupported:
                            st.toast(f"{robot_name}: {reason}")
                        st.error(
                            f"Hardware mode not supported for: {', '.join(r[0] for r in unsupported)}. "
                            "These robots only have simulation adapters."
                        )
                        st.stop()

                with st.spinner("Starting session..."):
                    s_cfg = config_data["streaming"]
                    r_cfg = config_data["recording"]
                    h_cfg = config_data["hub"]
                    enable_sim_recording = r_cfg["enable_recording"] and not dataset_playback_mode
                    teleop_config = TeleopClientConfig(
                        host_address=teleop_host,
                        robot_interface=True,
                        input_device="none" if replay_mode else "vr",
                        sim_env=not hardware_mode,
                        remote_mode=remote_mode,
                        record_keypoints=record_keypoints,
                        record_teleop_trace=record_trace,
                        video_stream=s_cfg["enable_streaming"] if not hardware_mode else False,
                    )

                    # Build sim_config only for simulation mode
                    if not hardware_mode:
                        sim_config = SimServerConfig(
                            physics_rate=s_cfg["physics_rate"],
                            use_viewer=s_cfg["use_viewer"],
                            enable_streaming=s_cfg["enable_streaming"],
                            stream_camera=s_cfg["stream_camera"],
                            stream_cameras=s_cfg.get("stream_cameras"),
                            stream_port=s_cfg.get("stream_port", 8080),
                            stream_ports=s_cfg.get("stream_ports"),
                            stream_resolution=s_cfg["stream_resolution"],
                            stream_fps=s_cfg["stream_fps"],
                            stream_bitrate=s_cfg["stream_bitrate"],
                            enable_recording=enable_sim_recording,
                            dataset_dir=r_cfg["dataset_dir"]
                            if enable_sim_recording and not r_cfg["resume_recording"]
                            else None,
                            resume_dataset=r_cfg["resume_dataset_path"]
                            if enable_sim_recording and r_cfg["resume_recording"]
                            else None,
                            repo_id=(
                                r_cfg["resume_repo_id"]
                                if r_cfg["resume_source"] == "HF Hub"
                                else h_cfg["hf_repo_id"]
                            )
                            if enable_sim_recording
                            else None,
                            max_episodes=r_cfg["max_episodes"]
                            if enable_sim_recording and r_cfg["max_episodes"] > 0
                            else None,
                        )
                    else:
                        sim_config = None

                    success, msg = orchestrator.start_session(
                        robot_names=robot_names_for_session,
                        scene=config_data["selected_scene"],
                        laterality=config_data["selected_laterality"],
                        sim_config=sim_config,
                        teleop_config=teleop_config,
                        livekit_node_ip=teleop_host,
                    )
                    if success:
                        st.success(msg)
                        if dataset_playback_mode:
                            playback_ok, playback_msg = orchestrator.start_playback(
                                playback_dataset_path,
                                playback_episode,
                            )
                            if playback_ok:
                                st.info(f"▶️ {playback_msg}")
                            else:
                                st.error(f"Playback failed: {playback_msg}")
                        # Recording and streaming only available in simulation mode
                        if not hardware_mode:
                            r_cfg = config_data["recording"]
                            s_cfg = config_data["streaming"]
                            st.session_state["recording_session_active"] = enable_sim_recording
                            st.session_state["stream_resolution"] = s_cfg["stream_resolution"]
                            st.session_state["sim_streaming_enabled"] = s_cfg["enable_streaming"]
                            st.session_state["sim_stream_cameras"] = s_cfg.get("stream_cameras")
                            st.session_state["sim_stream_port"] = s_cfg.get("stream_port", 8080)
                            st.session_state["sim_stream_ports"] = s_cfg.get("stream_ports")
                        else:
                            st.session_state["recording_session_active"] = False
                            # Start hardware camera streaming if enabled
                            s_cfg = config_data["streaming"]
                            camera_failed = False
                            if s_cfg["enable_streaming"]:
                                camera_ok, camera_msg = orchestrator.start_hardware_camera_streams(
                                    s_cfg.get("camera_streams", []),
                                    livekit_node_ip=teleop_host,
                                )
                                if camera_ok:
                                    st.info(f"📹 {camera_msg}")
                                    st.session_state["stream_resolution"] = s_cfg["stream_resolution"]
                                    st.session_state["hardware_stream_host"] = teleop_host
                                    # Start video recording if requested
                                    if record_video:
                                        rec_ok, rec_msg = orchestrator.start_hardware_video_recording(
                                            fps=s_cfg["stream_fps"],
                                        )
                                        if rec_ok:
                                            st.info(f"🔴 {rec_msg}")
                                            st.session_state["recording_session_active"] = True
                                            st.session_state["hw_video_output_path"] = (
                                                orchestrator._hw_video_output_path
                                            )
                                        else:
                                            st.warning(f"Video recording failed: {rec_msg}")
                                else:
                                    camera_failed = True
                                    st.warning(f"Camera streaming failed: {camera_msg}")
                                    st.session_state["stream_resolution"] = None
                            else:
                                st.session_state["stream_resolution"] = None

                            if r_cfg["enable_recording"]:
                                if camera_failed:
                                    st.error("Dataset recording not started because camera streams failed.")
                                else:
                                    dataset_dir = (
                                        r_cfg["resume_dataset_path"]
                                        if r_cfg["resume_recording"]
                                        else r_cfg["dataset_dir"]
                                    )
                                    repo_id = (
                                        r_cfg["resume_repo_id"]
                                        if r_cfg["resume_source"] == "HF Hub"
                                        else h_cfg["hf_repo_id"]
                                    )
                                    dataset_ok, dataset_msg = orchestrator.start_hardware_dataset_recording(
                                        dataset_dir=dataset_dir,
                                        robot_names=robot_names_for_session,
                                        laterality=config_data["selected_laterality"],
                                        fps=s_cfg["stream_fps"],
                                        repo_id=repo_id or None,
                                        resume=r_cfg["resume_recording"],
                                        teleop_host=teleop_host,
                                        input_device=teleop_config.input_device,
                                    )
                                    if dataset_ok:
                                        st.info(f"📼 {dataset_msg}")
                                        st.session_state["recording_session_active"] = True
                                        st.session_state["hw_dataset_output_path"] = dataset_dir
                                    else:
                                        st.error(f"Dataset recording failed: {dataset_msg}")
                        st.session_state["session_mobile_robot"] = config_data["selected_mobile"]
                        st.session_state["hardware_mode"] = hardware_mode
                        if config_data["selected_mobile"]:
                            init_broadcaster_in_session()
                    else:
                        st.error(msg)
                st.rerun()
            else:
                st.error("Please select at least one robot (arm or hand)")

    with button_col2:
        stop_disabled = status.state not in (SessionState.RUNNING, SessionState.ERROR)
        if st.button(
            "Stop Session",
            disabled=stop_disabled,
            use_container_width=True,
        ):
            with st.spinner("Stopping session..."):
                success, msg = orchestrator.stop_session()
                if success:
                    st.success(msg)
                    st.session_state["recording_session_active"] = False
                    st.session_state["show_push_dialog"] = False
                    st.session_state["session_mobile_robot"] = None
                    cleanup_broadcaster_in_session()
                else:
                    st.error(msg)
            st.rerun()
