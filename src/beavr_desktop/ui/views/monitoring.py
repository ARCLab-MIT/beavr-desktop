import streamlit as st
from beavr_configs.sim.schemas import RuleInfoKey

from beavr_desktop.session.orchestrator import SessionState


def render_monitoring(orchestrator, status):
    """Render task monitoring and session info."""
    if status.error:
        st.error(f"**Error:** {status.error}")

    task_status = {}
    if status.state == SessionState.RUNNING:
        task_status = orchestrator.get_task_status()

    if status.state == SessionState.RUNNING:
        st.divider()
        if "error" not in task_status:
            st.subheader("🎯 Task Monitoring")
            t_col1, t_col2, t_col3 = st.columns(3)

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

            if dist is not None:
                progress = max(0.0, min(1.0, 1.0 - dist))
                st.progress(progress, text=f"Proximity: {progress * 100:.1f}%")

        st.subheader("📊 Session Info")
        info = status.info
        info_col1, info_col2 = st.columns(2)
        with info_col1:
            st.metric("Robots", ", ".join(info.robots))
            st.metric("Laterality", info.laterality_str.title())
        with info_col2:
            st.metric("Scene", info.scene.value if info.scene else "unknown")
            st.caption(f"Ports: Action={info.action_port}, Obs={info.observation_port}")
