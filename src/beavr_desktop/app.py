import streamlit as st

from beavr_desktop.manager import BeavrManager

st.set_page_config(
    page_title="Beavr Control Center",
    page_icon="🦫",
    layout="wide",
)

st.title("🦫 Beavr Control Center")

if "manager" not in st.session_state:
    st.session_state.manager = BeavrManager()

manager = st.session_state.manager

robots = manager.list_robots()
selected_robot = st.sidebar.selectbox("Select Robot", robots)

col1, col2 = st.columns(2)

with col1:
    st.subheader("Simulation")
    sim_key = f"sim_{selected_robot}"
    status = manager.get_status(sim_key)
    st.write(f"Status: {status}")
    if status != "RUNNING":
        if st.button("Start Simulation"):
            success, msg = manager.start_sim(selected_robot)
            st.toast(msg)
            st.rerun()
    else:
        if st.button("Stop Simulation"):
            manager.stop_session(sim_key)
            st.rerun()

with col2:
    st.subheader("Teleoperation")
    teleop_key = f"teleop_{selected_robot}"
    status = manager.get_status(teleop_key)
    st.write(f"Status: {status}")

    laterality = st.selectbox("Laterality", ["right", "left", "bimanual"])

    if status != "RUNNING":
        if st.button("Start Teleop"):
            success, msg = manager.start_teleop(selected_robot, laterality, sim_env=True)
            st.toast(msg)
            st.rerun()
    else:
        if st.button("Stop Teleop"):
            manager.stop_session(teleop_key)
            st.rerun()
