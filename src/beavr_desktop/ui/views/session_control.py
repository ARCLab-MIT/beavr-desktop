import logging
import threading
from dataclasses import dataclass, field
from typing import Any

import streamlit as st
from beavr_configs.core.enums import Command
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

logger = logging.getLogger(__name__)


@dataclass
class _SessionStartTask:
    done: bool = False
    success: bool = False
    message: str = ""
    error: str | None = None
    cancel_requested: bool = False
    updates: dict[str, Any] = field(default_factory=dict)
    infos: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pending_playback: dict[str, Any] | None = None
    pending_live_resume: bool = False
    selected_mobile: str | None = None
    thread: threading.Thread | None = None


def _make_replay_trace_path() -> str:
    import datetime

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"/tmp/beavr_dataset_replay_trace_{ts}.csv"


def _run_session_start_task(
    task: _SessionStartTask,
    orchestrator,
    *,
    config_data: dict[str, Any],
    teleop_config: TeleopClientConfig,
    sim_config: SimServerConfig | None,
    dataset_playback_mode: bool,
    enable_sim_recording: bool,
    playback_dataset_path: str,
    playback_episode: int,
    record_trace: bool,
    record_video: bool,
) -> None:
    try:
        s_cfg = config_data["streaming"]
        r_cfg = config_data["recording"]
        h_cfg = config_data["hub"]
        hardware_mode = config_data.get("hardware_mode", False)
        robot_names_for_session = config_data["robot_names"]
        teleop_host = config_data["teleop_host"]

        success, msg = orchestrator.start_session(
            robot_names=robot_names_for_session,
            scene=config_data["selected_scene"],
            laterality=config_data["selected_laterality"],
            sim_config=sim_config,
            teleop_config=teleop_config,
            livekit_node_ip=teleop_host,
        )
        if not success:
            task.success = False
            task.error = msg
            return

        if task.cancel_requested:
            orchestrator.stop_session()
            task.success = False
            task.error = "Startup canceled"
            return

        should_resume_after_setup = not dataset_playback_mode and not enable_sim_recording
        playback_blocked = False

        if not hardware_mode:
            task.updates.update(
                {
                    "recording_session_active": enable_sim_recording,
                    "stream_resolution": s_cfg["stream_resolution"],
                    "sim_streaming_enabled": s_cfg["enable_streaming"],
                    "sim_stream_cameras": s_cfg.get("stream_cameras"),
                    "sim_stream_port": s_cfg.get("stream_port", 8080),
                    "sim_stream_ports": s_cfg.get("stream_ports"),
                }
            )
        else:
            task.updates["recording_session_active"] = False
            camera_failed = False
            if s_cfg["enable_streaming"]:
                camera_ok, camera_msg = orchestrator.start_hardware_camera_streams(
                    s_cfg.get("camera_streams", []),
                    livekit_node_ip=teleop_host,
                )
                if camera_ok:
                    task.infos.append(f"Camera streams: {camera_msg}")
                    task.updates["stream_resolution"] = s_cfg["stream_resolution"]
                    task.updates["hardware_stream_host"] = teleop_host
                    if record_video:
                        rec_ok, rec_msg = orchestrator.start_hardware_video_recording(
                            fps=s_cfg["stream_fps"],
                        )
                        if rec_ok:
                            task.infos.append(f"Debug video: {rec_msg}")
                            task.updates["recording_session_active"] = True
                            video_status = orchestrator.hardware_video_recording_status()
                            task.updates["hw_video_output_path"] = video_status.get("output_path")
                            task.updates["hw_video_output_paths"] = video_status.get("outputs", {})
                        else:
                            task.warnings.append(f"Video recording failed: {rec_msg}")
                else:
                    camera_failed = True
                    task.warnings.append(f"Camera streaming failed: {camera_msg}")
                    task.updates["stream_resolution"] = None
            else:
                task.updates["stream_resolution"] = None

            if dataset_playback_mode and record_video and camera_failed:
                task.error = "Playback not started because debug video recording needs camera streams."
                playback_blocked = True

            if r_cfg["enable_recording"]:
                if camera_failed:
                    task.warnings.append("Dataset recording not started because camera streams failed.")
                else:
                    dataset_dir = (
                        r_cfg["resume_dataset_path"] if r_cfg["resume_recording"] else r_cfg["dataset_dir"]
                    )
                    repo_id = (
                        r_cfg["resume_repo_id"] if r_cfg["resume_source"] == "HF Hub" else h_cfg["hf_repo_id"]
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
                        task.infos.append(f"Dataset: {dataset_msg}")
                        task.updates["recording_session_active"] = True
                        task.updates["hw_dataset_output_path"] = dataset_dir
                    else:
                        task.error = f"Dataset recording failed: {dataset_msg}"

        if task.cancel_requested:
            orchestrator.stop_session()
            task.success = False
            task.error = "Startup canceled"
            return

        if dataset_playback_mode and not playback_blocked:
            task.pending_playback = {
                "dataset_path": playback_dataset_path,
                "episode_index": playback_episode,
                "trace_path": _make_replay_trace_path() if record_trace else None,
            }
        elif should_resume_after_setup:
            task.pending_live_resume = True

        task.selected_mobile = config_data["selected_mobile"]
        task.updates["hardware_mode"] = hardware_mode
        task.updates["session_mobile_robot"] = config_data["selected_mobile"]
        task.success = task.error is None
        task.message = msg
    except Exception as exc:
        logger.exception("Session startup task failed")
        task.success = False
        task.error = str(exc)
    finally:
        task.done = True


def _resume_live_session_if_pending(orchestrator, status) -> None:
    if not st.session_state.get("pending_live_resume", False):
        return
    if status.state != SessionState.RUNNING:
        return

    st.session_state.pop("pending_live_resume", None)
    import threading
    import time

    def _resume_after_ui_ready() -> None:
        time.sleep(0.5)
        ok, msg = orchestrator.send_teleop_command(Command.resume, use_handshake=True)
        if not ok:
            logger.warning("Deferred startup resume failed: %s", msg)

    threading.Thread(target=_resume_after_ui_ready, name="DeferredTeleopResume", daemon=True).start()
    st.toast("Session ready; resuming motion")


def _start_playback_if_pending(orchestrator, status) -> None:
    pending = st.session_state.pop("pending_playback_start", None)
    if not pending:
        return
    if status.state != SessionState.RUNNING:
        st.session_state["pending_playback_start"] = pending
        return

    playback_ok, playback_msg = orchestrator.start_playback(
        pending["dataset_path"],
        pending["episode_index"],
        trace_path=pending.get("trace_path"),
    )
    if playback_ok:
        st.toast(playback_msg)
        if pending.get("trace_path"):
            st.session_state["replay_trace_output_path"] = pending["trace_path"]
    else:
        st.error(f"Playback failed: {playback_msg}")


def _consume_session_start_task() -> bool:
    task: _SessionStartTask | None = st.session_state.get("session_start_task")
    if task is None:
        return False

    if not task.done:
        st.info("Session is starting in the background. Stop Session is available.")
        return True

    for key, value in task.updates.items():
        st.session_state[key] = value
    if task.pending_playback:
        st.session_state["pending_playback_start"] = task.pending_playback
    if task.pending_live_resume:
        st.session_state["pending_live_resume"] = True
    if task.selected_mobile:
        init_broadcaster_in_session()

    st.session_state.pop("session_start_task", None)

    if task.success:
        st.toast(task.message or "Session started")
        for msg in task.infos:
            st.toast(msg)
        for msg in task.warnings:
            st.warning(msg)
    else:
        st.error(task.error or "Session startup failed")

    return False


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

    startup_running = _consume_session_start_task()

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

    start_disabled = startup_running or status.state not in (SessionState.IDLE, SessionState.ERROR)
    playback_enabled = bool(st.session_state.get("playback_enabled", False))
    streaming_cfg = config_data["streaming"]
    playback_cfg = config_data["recording"]
    available_playback_datasets = playback_cfg.get("available_datasets", [])
    datasets_dir = playback_cfg.get("datasets_dir")
    selected_playback_dataset = st.session_state.get("playback_dataset_select")
    if selected_playback_dataset not in available_playback_datasets:
        selected_playback_dataset = available_playback_datasets[0] if available_playback_datasets else None
    playback_dataset_path = (
        str(datasets_dir / selected_playback_dataset) if datasets_dir and selected_playback_dataset else ""
    )
    playback_episode = int(st.session_state.get("playback_episode_select", 0))
    dataset_playback_mode = playback_enabled

    # Check if VR is needed (skipped for dataset playback).
    needs_vr = not dataset_playback_mode and (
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

    if dataset_playback_mode and not playback_dataset_path and not start_disabled:
        st.warning("Select a dataset in Episode Playback before starting.")
        start_disabled = True

    if streaming_cfg["enable_streaming"] and not start_disabled:
        if hardware_mode and not streaming_cfg.get("camera_streams"):
            st.warning("Select at least one hardware camera stream before starting.")
            start_disabled = True
        elif not hardware_mode and not streaming_cfg.get("stream_cameras"):
            st.warning("Select at least one simulation camera before starting.")
            start_disabled = True

    debug_options = (
        ["Off", "Trace", "Video", "Trace + Video"]
        if dataset_playback_mode
        else ["Off", "Keypoints", "Keypoints + Trace", "Video", "Keypoints + Video"]
    )
    debug_help = (
        "Off: no debug capture. "
        "Trace: save replayed action commands to /tmp/beavr_dataset_replay_trace_*.csv. "
        "Video: record camera stream to /tmp/beavr_video_*.mp4."
        if dataset_playback_mode
        else "Off: no recording. "
        "Keypoints: save post-filter hand keypoints to /tmp/beavr_keypoints_*.npz. "
        "Trace: also save arm operator command traces to /tmp/beavr_teleop_trace_*.csv. "
        "Video: record camera stream to /tmp/beavr_video_*.mp4."
    )
    recording_mode = st.radio(
        "Debug Capture",
        options=debug_options,
        index=0,
        horizontal=True,
        disabled=start_disabled,
        help=debug_help,
    )
    record_keypoints = "Keypoints" in recording_mode and not dataset_playback_mode
    record_trace = "Trace" in recording_mode
    record_video = "Video" in recording_mode

    if hardware_mode and record_video and not streaming_cfg["enable_streaming"] and not start_disabled:
        st.warning("Enable camera streaming before recording hardware debug video.")
        start_disabled = True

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

                s_cfg = config_data["streaming"]
                r_cfg = config_data["recording"]
                h_cfg = config_data["hub"]
                enable_sim_recording = r_cfg["enable_recording"] and not dataset_playback_mode
                teleop_config = TeleopClientConfig(
                    host_address=teleop_host,
                    robot_interface=True,
                    operate=not dataset_playback_mode,
                    input_device="none" if dataset_playback_mode else "vr",
                    sim_env=not hardware_mode,
                    remote_mode=remote_mode,
                    start_paused=True,
                    record_keypoints=record_keypoints,
                    record_teleop_trace=record_trace and not dataset_playback_mode,
                    video_stream=s_cfg["enable_streaming"] if not hardware_mode else False,
                )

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

                task = _SessionStartTask()
                thread = threading.Thread(
                    target=_run_session_start_task,
                    name="SessionStartup",
                    daemon=True,
                    kwargs={
                        "task": task,
                        "orchestrator": orchestrator,
                        "config_data": dict(config_data),
                        "teleop_config": teleop_config,
                        "sim_config": sim_config,
                        "dataset_playback_mode": dataset_playback_mode,
                        "enable_sim_recording": enable_sim_recording,
                        "playback_dataset_path": playback_dataset_path,
                        "playback_episode": playback_episode,
                        "record_trace": record_trace,
                        "record_video": record_video,
                    },
                )
                task.thread = thread
                st.session_state["session_start_task"] = task
                thread.start()
                st.rerun()
            else:
                st.error("Please select at least one robot (arm or hand)")

    with button_col2:
        stop_disabled = status.state == SessionState.STOPPING or (
            not startup_running and status.state == SessionState.IDLE
        )
        if st.button(
            "Stop Session",
            disabled=stop_disabled,
            use_container_width=True,
        ):
            task: _SessionStartTask | None = st.session_state.get("session_start_task")
            if task is not None and not task.done:
                task.cancel_requested = True
            with st.spinner("Stopping session..."):
                success, msg = orchestrator.stop_session()
                if success:
                    st.success(msg)
                    st.session_state["recording_session_active"] = False
                    st.session_state["show_push_dialog"] = False
                    st.session_state["session_mobile_robot"] = None
                    st.session_state.pop("pending_playback_start", None)
                    st.session_state.pop("pending_live_resume", None)
                    st.session_state.pop("playback_control_busy_until", None)
                    cleanup_broadcaster_in_session()
                else:
                    st.error(msg)
            st.rerun()

    _resume_live_session_if_pending(orchestrator, status)
    _start_playback_if_pending(orchestrator, status)
    if startup_running:
        import time

        time.sleep(0.5)
        st.rerun()
