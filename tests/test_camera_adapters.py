from types import SimpleNamespace

from beavr_desktop.session.cameras import adapters


def test_opencv_adapter_requests_mjpg_for_hardware_cameras(monkeypatch):
    import beavr_teleop.teleop.cameras as cameras

    captured_configs = []

    class FakeOpenCVCamera:
        stats = SimpleNamespace()
        width = 640
        height = 480

        def __init__(self, config):
            captured_configs.append(config)

        def connect(self):
            pass

    monkeypatch.setattr(cameras, "OpenCVCamera", FakeOpenCVCamera)

    adapter = adapters.create_camera_adapter(
        camera_type=adapters.CAMERA_TYPE_OPENCV,
        device="/dev/video7",
        resolution=(640, 480),
        fps=30,
    )
    adapter.connect()

    assert captured_configs[-1].fourcc == "MJPG"


def test_realsense_adapter_passes_profile_capture_settings(monkeypatch):
    import beavr_teleop.teleop.cameras as cameras

    captured_configs = []

    class FakeRealSenseCamera:
        stats = SimpleNamespace()
        width = 1280
        height = 720

        def __init__(self, config):
            captured_configs.append(config)

        def connect(self):
            pass

    monkeypatch.setattr(cameras, "RealSenseCamera", FakeRealSenseCamera)

    adapter = adapters.create_camera_adapter(
        camera_type=adapters.CAMERA_TYPE_REALSENSE,
        device="211122063527",
        resolution=(1280, 720),
        fps=30,
        record_depth=True,
        align_depth_to_color=True,
        advanced_config_path="/tmp/d415-close-range.json",
        enable_confidence=True,
    )
    adapter.connect()

    config = captured_configs[-1]
    assert config.serial_number_or_name == "211122063527"
    assert config.use_depth is True
    assert config.align_depth_to_color is True
    assert config.advanced_config_path == "/tmp/d415-close-range.json"
    assert config.enable_confidence is True


def test_realsense_adapter_exposes_calibration_metadata(monkeypatch):
    import beavr_teleop.teleop.cameras as cameras

    calibration_metadata = {
        "source": "realsense_sdk",
        "calibration_status": "ok",
        "intrinsics": {"fx": 615.0},
        "depth": None,
    }

    class FakeRealSenseCamera:
        stats = SimpleNamespace()
        width = 640
        height = 480

        def __init__(self, config):
            pass

        def connect(self):
            pass

        def get_calibration_metadata(self):
            return calibration_metadata

    monkeypatch.setattr(cameras, "RealSenseCamera", FakeRealSenseCamera)

    adapter = adapters.create_camera_adapter(
        camera_type=adapters.CAMERA_TYPE_REALSENSE,
        device="254622075390",
        resolution=(640, 480),
        fps=30,
        record_depth=True,
    )
    adapter.connect()

    assert adapter.get_calibration_metadata() == calibration_metadata


def test_discover_hardware_cameras_prefers_realsense_sdk_over_v4l2_nodes(monkeypatch):
    monkeypatch.setattr(
        adapters,
        "_discover_realsense_cameras",
        lambda: [
            {
                "name": "Intel RealSense D435",
                "id": "123456",
                "camera_type": adapters.CAMERA_TYPE_REALSENSE,
                "modalities": (adapters.MODALITY_RGB, adapters.MODALITY_DEPTH),
                "record_depth": True,
            }
        ],
    )
    monkeypatch.setattr(
        adapters,
        "_discover_opencv_cameras",
        lambda include_builtin=False: [
            {"name": "Intel(R) RealSense(TM) Depth Camera", "id": "/dev/video4"},
            {"name": "Anker PowerConf C200", "id": "/dev/video6"},
        ],
    )

    cameras = adapters.discover_hardware_cameras()

    assert [camera["id"] for camera in cameras] == ["123456", "/dev/video6"]
    assert cameras[0]["camera_type"] == adapters.CAMERA_TYPE_REALSENSE
    assert cameras[0]["record_depth"] is True


def test_d415_discovery_does_not_apply_an_automatic_profile(monkeypatch):
    import beavr_teleop.teleop.cameras as cameras

    class FakeRealSenseCamera:
        @staticmethod
        def find_cameras():
            return [{"name": "Intel RealSense D415", "id": "211122063527"}]

    monkeypatch.setattr(cameras, "RealSenseCamera", FakeRealSenseCamera)

    camera = adapters._discover_realsense_cameras()[0]

    assert camera["record_depth"] is True
    assert "camera_profile" not in camera
    assert "stream_resolution" not in camera
    assert "stream_fps" not in camera
    assert "advanced_config_path" not in camera
