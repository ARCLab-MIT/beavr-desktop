from types import SimpleNamespace

from beavr_configs.core.enums import HandSide

from beavr_desktop.session.orchestrator import SessionOrchestrator


def test_hardware_dataset_recording_requires_active_camera_streams():
    orchestrator = SessionOrchestrator(SimpleNamespace())

    ok, message = orchestrator.start_hardware_dataset_recording(
        dataset_dir="/tmp/beavr-test-empty-camera-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
    )

    assert not ok
    assert "No active hardware camera streams" in message
