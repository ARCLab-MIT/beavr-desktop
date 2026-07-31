from beavr_configs.teleop.schemas import (
    BuiltComponents,
    FingerCurlCorrectionConfig,
    TeleopClientConfig,
)

from beavr_desktop.session.manager import ProcessManager


def test_start_teleop_preserves_video_stream_flag(monkeypatch):
    import beavr_teleop.teleop.configs.factory.config_factory as config_factory

    captured = {}

    def fake_build_session_components(session, discovery=None):
        captured["session"] = session
        return BuiltComponents()

    monkeypatch.setattr(config_factory, "build_session_components", fake_build_session_components)
    monkeypatch.setattr(ProcessManager, "_launch", lambda self, key, cmd: (True, "ok"))

    manager = ProcessManager()
    success, _ = manager.start_teleop(
        robot_names=["arm_xarm7"],
        laterality="right",
        config=TeleopClientConfig(sim_env=True, video_stream=True),
    )

    assert success
    assert captured["session"].video_stream is True


def test_start_teleop_preserves_finger_curl_correction(monkeypatch):
    import beavr_teleop.teleop.configs.factory.config_factory as config_factory

    captured = {}

    def fake_build_session_components(session, discovery=None):
        captured["session"] = session
        return BuiltComponents()

    monkeypatch.setattr(config_factory, "build_session_components", fake_build_session_components)
    monkeypatch.setattr(ProcessManager, "_launch", lambda self, key, cmd: (True, "ok"))

    correction = FingerCurlCorrectionConfig()
    manager = ProcessManager()
    success, _ = manager.start_teleop(
        robot_names=["hand_leap"],
        laterality="right",
        config=TeleopClientConfig(sim_env=True, finger_curl_correction=correction),
    )

    assert success
    assert captured["session"].finger_curl_correction is correction


def test_start_teleop_preserves_explicit_kalman_setting(monkeypatch):
    import beavr_teleop.teleop.configs.factory.config_factory as config_factory

    captured = {}

    def fake_build_session_components(session, discovery=None):
        captured["session"] = session
        return BuiltComponents()

    monkeypatch.setattr(config_factory, "build_session_components", fake_build_session_components)
    monkeypatch.setattr(ProcessManager, "_launch", lambda self, key, cmd: (True, "ok"))

    manager = ProcessManager()
    success, _ = manager.start_teleop(
        robot_names=["arm_xarm7"],
        laterality="right",
        config=TeleopClientConfig(sim_env=True, remote_mode=True, kalman_enabled=True),
    )

    assert success
    assert captured["session"].kalman_enabled is True
