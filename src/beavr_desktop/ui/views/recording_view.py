import logging
import time

import streamlit as st
from beavr_configs.sim.schemas import RuleInfoKey

from beavr_desktop.session.orchestrator import SessionState
from beavr_desktop.ui.components.keyboard_panel import get_broadcaster_from_session, render_keyboard_panel
from beavr_desktop.ui.views.streaming_view import _stream_url_for_port

logger = logging.getLogger(__name__)


def _render_hardware_recording_view(orchestrator) -> None:
    """Simplified recording panel for hardware mode."""
    st.header("📺 Hardware Recording")

    dataset_status = orchestrator.hardware_dataset_recording_status()
    video_status = orchestrator.hardware_video_recording_status()

    if dataset_status["active"]:
        st.markdown(f"🔴 **LeRobot Dataset** → `{dataset_status['dataset_dir']}`")
        d_col1, d_col2, d_col3, d_col4, d_col5, d_col6 = st.columns(6)
        with d_col1:
            st.metric("Dataset Frames", dataset_status["frame_count"])
        with d_col2:
            st.metric("Measured FPS", f"{dataset_status['fps']:.1f}")
        with d_col3:
            st.metric("Target FPS", f"{dataset_status.get('target_fps', 0):.0f}")
        with d_col4:
            st.metric("Timing Invalid", dataset_status.get("timing_invalid_count", 0))
        with d_col5:
            st.metric("Queue", dataset_status["queue_size"])
        with d_col6:
            st.metric("Dropped", dataset_status.get("dropped_frame_count", 0))
        if dataset_status.get("schedule_lag_count", 0) or dataset_status.get("skipped_frame_count", 0):
            st.caption(
                f"Schedule lag frames: {dataset_status.get('schedule_lag_count', 0)} | "
                f"Skipped frames: {dataset_status.get('skipped_frame_count', 0)}"
            )
        if dataset_status["last_error"]:
            st.warning(dataset_status["last_error"])

    finalization_state = dataset_status.get("finalization_state", "idle")
    finalization_message = dataset_status.get("finalization_message")
    if finalization_state == "finalizing":
        st.info(finalization_message or "Finalizing hardware dataset")
    elif finalization_state == "complete":
        st.success(finalization_message or "Hardware dataset finalized")
    elif finalization_state == "failed":
        st.error(dataset_status.get("finalization_last_error") or "Hardware dataset finalization failed")

    if video_status["active"]:
        outputs = video_status.get("outputs") or {}
        if outputs:
            st.markdown(f"🔴 **Debug Video** → {len(outputs)} active camera(s)")
            for output_path in outputs.values():
                st.caption(f"`{output_path}`")
        else:
            output_path = video_status["output_path"]
            st.markdown(f"🔴 **Debug Video** → `{output_path}`")
        v_col1, v_col2, v_col3 = st.columns(3)
        with v_col1:
            st.metric("Video Frames", video_status["frame_count"])
        with v_col2:
            st.metric("Video FPS", f"{video_status['fps']:.1f}")
        with v_col3:
            st.metric("Video Cameras", video_status.get("camera_count", 1))

    st.caption("Hardware recordings are finalized when you stop the session.")

    res = st.session_state.get("stream_resolution", (1280, 720))
    aspect_ratio = res[1] / res[0] if res[0] > 0 else 0.5625
    stream_height = int(min(800, 1200) * aspect_ratio) + 50
    stream_url = _stream_url_for_port(8080, st.session_state.get("hardware_stream_host"))
    st.components.v1.iframe(stream_url, height=stream_height, scrolling=False)

    if st.session_state.get("session_mobile_robot"):
        broadcaster = get_broadcaster_from_session()
        render_keyboard_panel(broadcaster=broadcaster, key="hw_recording_keyboard_panel")

    st.divider()


def render_recording_view(orchestrator, status):
    """Render the full recording view with episode controls."""
    if not (status.state == SessionState.RUNNING and st.session_state.get("recording_session_active")):
        return

    hardware_mode = st.session_state.get("hardware_mode", False)
    st.divider()

    if hardware_mode:
        _render_hardware_recording_view(orchestrator)
        return

    st.header("📺 Dataset Recording")

    task_status = orchestrator.get_task_status()
    episode_status = orchestrator.get_episode_status()

    ep_state = episode_status.get("state", "unknown") if "error" not in episode_status else "idle"
    ep_id = episode_status.get("episode_id", 0) if "error" not in episode_status else 0
    frame_count = episode_status.get("frame_count", 0) if "error" not in episode_status else 0

    # Task Monitoring
    if "error" not in task_status:
        t_col1, t_col2, t_col3, t_col4 = st.columns(4)
        reward = task_status.get("reward", 0.0)
        terminated = task_status.get("terminated", False)
        info = task_status.get("info", {})

        with t_col1:
            st.metric("Reward", f"{reward:.2f}")

        with t_col2:
            if terminated:
                if info.get(RuleInfoKey.IS_SUCCESS.value):
                    st.success("✅ SUCCESS")
                else:
                    st.error("❌ FAILED")
            else:
                st.info("RUNNING")

        with t_col3:
            dist = info.get(RuleInfoKey.DISTANCE.value)
            if dist is not None:
                st.metric("Distance to Goal", f"{dist:.3f}m")

        with t_col4:
            recorded_count = max(0, ep_id - 1)
            max_ep = episode_status.get("max_episodes")
            st.metric("Recorded", f"{recorded_count} / {max_ep}" if max_ep else str(recorded_count))

    # Status Badge
    badge_class = (
        "badge-recording"
        if ep_state == "recording"
        else "badge-paused"
        if ep_state == "paused"
        else "badge-idle"
    )
    badge_text = ep_state.upper()
    st.markdown(
        f'<span class="recording-status-badge {badge_class}">{"🔴 " if ep_state == "recording" else "⏸️ " if ep_state == "paused" else "⚫ "}{badge_text}</span>',
        unsafe_allow_html=True,
    )

    if ep_state != "idle":
        recorded_count = max(0, ep_id - 1)
        max_ep = episode_status.get("max_episodes")
        ep_info = f"Episode {ep_id}" + (f" of {max_ep}" if max_ep else "")
        st.caption(f"{ep_info} • {frame_count} frames • {recorded_count} recorded so far")

    # Auto-transition Logic
    auto_next_episode = st.session_state.get("auto_next_episode", True)
    if "error" not in task_status:
        task_ep_id = task_status.get("episode_id")
        if task_ep_id is not None and int(task_ep_id) == int(ep_id):
            terminated = task_status.get("terminated", False)
            is_success = task_status.get("info", {}).get(RuleInfoKey.IS_SUCCESS.value, False)
            last_triggered = st.session_state.get("last_auto_transition_ep", -1)

            if (
                (terminated or task_status.get("truncated", False))
                and auto_next_episode
                and ep_state == "recording"
                and int(ep_id) != last_triggered
            ):
                st.session_state["last_auto_transition_ep"] = int(ep_id)
                msg = (
                    "✅ Task Success! Transitioning..."
                    if is_success
                    else "⏱️ Episode Terminated. Transitioning..."
                )
                st.toast(msg)

                countdown_val = st.session_state.get("countdown_break", 3)
                orchestrator.prepare_for_episode()
                orchestrator.pause_recording()
                success, msg = orchestrator.next_episode(paused=True)
                if success:
                    st.session_state["countdown_active"] = True
                    st.session_state["countdown_remaining"] = countdown_val
                    st.session_state["pending_resume"] = True
                else:
                    st.error(f"❌ Failed to transition: {msg}")
                st.rerun()

    # Stream
    stream_host = getattr(status.info, "stream_host", None) if status.info is not None else None
    stream_host = stream_host or st.session_state.get("sim_stream_host")
    stream_port = (
        getattr(status.info, "stream_port", None)
        if status.info is not None
        else st.session_state.get("sim_stream_port", 8080)
    )
    stream_url = _stream_url_for_port(stream_port or 8080, stream_host)
    res = st.session_state.get("stream_resolution", (1280, 720))
    aspect_ratio = res[1] / res[0] if res[0] > 0 else 0.5625
    stream_height = int(min(800, 1200) * aspect_ratio) + 50
    st.components.v1.iframe(stream_url, height=stream_height, scrolling=False)

    if st.session_state.get("session_mobile_robot"):
        broadcaster = get_broadcaster_from_session()
        render_keyboard_panel(broadcaster=broadcaster, key="recording_keyboard_panel")

    st.divider()

    # Countdown Handling
    if st.session_state.get("countdown_active", False):
        remaining = st.session_state.get("countdown_remaining", 0)
        if remaining > 0:
            st.markdown(
                f'<div class="countdown-container"><div class="countdown-text">Starting in {remaining}...</div></div>',
                unsafe_allow_html=True,
            )
            if st.button("⏹️ Cancel & Stop Recording", use_container_width=True, type="secondary"):
                st.session_state["countdown_active"] = False
                st.session_state["pending_start_recording"] = False
                st.session_state["pending_resume"] = False
                with st.spinner("Finalizing dataset..."):
                    success, msg = orchestrator.stop_recording()
                if success:
                    st.success("Recording stopped cleanly")
                    if st.session_state.get("push_to_hub_enabled"):
                        st.session_state["show_push_dialog"] = True
                else:
                    st.error(msg)
                st.rerun()
            time.sleep(1)
            st.session_state["countdown_remaining"] = remaining - 1
            st.rerun()
        else:
            st.session_state["countdown_active"] = False
            orchestrator.finish_episode_transition()
            if st.session_state.get("pending_start_recording", False):
                st.session_state["pending_start_recording"] = False
                success, msg = orchestrator.resume_recording()  # Already started paused
            elif st.session_state.get("pending_resume", False):
                st.session_state["pending_resume"] = False
                success, msg = orchestrator.resume_recording()

            if not success:
                st.error(f"Failed to resume: {msg}")
            st.rerun()

    # Episode Controls
    st.subheader("🎬 Episode Controls")
    rec_col1, rec_col2, rec_col3, rec_col4 = st.columns(4)
    countdown_val = st.session_state.get("countdown_break", 3)

    with rec_col1:
        if ep_state == "idle":
            if st.button("🎬 Start Recording", use_container_width=True, type="primary", key="rec_start_btn"):
                orchestrator.prepare_for_episode()
                success, msg = orchestrator.start_recording(paused=True)
                if success:
                    st.session_state.update(
                        {
                            "countdown_active": True,
                            "countdown_remaining": countdown_val,
                            "pending_start_recording": True,
                        }
                    )
                else:
                    st.error(f"Failed to start recording: {msg}")
                st.rerun()
        elif ep_state == "paused":
            if st.button("▶️ Resume", use_container_width=True, key="rec_resume_btn"):
                success, msg = orchestrator.resume_recording()
                if success:
                    st.toast(msg)
                else:
                    st.error(msg)
                st.rerun()
        else:
            if st.button("⏸️ Pause", use_container_width=True, key="rec_pause_btn"):
                success, msg = orchestrator.pause_recording()
                if success:
                    st.toast(msg)
                else:
                    st.error(msg)
                st.rerun()

    with rec_col2:
        if st.button(
            "✅ Next Episode", use_container_width=True, disabled=(ep_state == "idle"), key="rec_next_btn"
        ):
            orchestrator.prepare_for_episode()
            orchestrator.pause_recording()
            success, msg = orchestrator.next_episode(paused=True)
            if success:
                st.session_state.update(
                    {
                        "countdown_active": True,
                        "countdown_remaining": countdown_val,
                        "pending_resume": True,
                    }
                )
            else:
                st.error(msg)
                orchestrator.resume_recording()
            st.rerun()

    with rec_col3:
        if st.button(
            "🔄 Redo Episode", use_container_width=True, disabled=(ep_state == "idle"), key="rec_redo_btn"
        ):
            orchestrator.prepare_for_episode()
            orchestrator.pause_recording()
            success, msg = orchestrator.redo_episode(paused=True)
            if success:
                st.session_state.update(
                    {
                        "countdown_active": True,
                        "countdown_remaining": countdown_val,
                        "pending_resume": True,
                    }
                )
            else:
                st.error(msg)
                orchestrator.resume_recording()
            st.rerun()

    with rec_col4:
        if st.button(
            "⏹️ Stop Recording",
            use_container_width=True,
            disabled=(ep_state == "idle"),
            key="rec_stop_btn",
        ):
            with st.spinner("Finalizing dataset..."):
                success, msg = orchestrator.stop_recording()
            if success:
                st.success(msg)
                if st.session_state.get("push_to_hub_enabled"):
                    st.session_state["show_push_dialog"] = True
            else:
                st.error(msg)
            st.rerun()

    # Auto-refresh
    if (
        ep_state == "recording"
        and not st.session_state.get("countdown_active", False)
        and not st.session_state.get("show_push_dialog", False)
    ):
        time.sleep(2)
        st.rerun()
