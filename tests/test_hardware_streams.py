import threading
from types import SimpleNamespace

from beavr_desktop.session import hardware_streams
from beavr_desktop.session.hardware_streams import (
    DEFAULT_HARDWARE_STREAM_PORT,
    HardwareCameraStreamManager,
    HardwareCameraStreamSpec,
)


class _FakeStats:
    frame_count = 12
    fps = 29.5
    drop_count = 1


class _FakeCamera:
    stats = _FakeStats()

    def __init__(self):
        self.disconnected = False

    def disconnect(self):
        self.disconnected = True


class _NoFrameStats:
    frame_count = 0
    fps = 0.0
    drop_count = 3


class _NoFrameCamera:
    stats = _NoFrameStats()

    def __init__(self):
        self.disconnected = False

    def async_read(self, timeout_ms=250):
        return None

    def disconnect(self):
        self.disconnected = True


class _FakeServer:
    def __init__(self, stop_event):
        self._stop_event = stop_event

    def request_shutdown(self):
        self._stop_event.set()


def _fake_runtime(spec, *, group_stream_ids=()):
    stop_event = threading.Event()
    return SimpleNamespace(
        spec=spec,
        camera=_FakeCamera(),
        server=_FakeServer(stop_event),
        thread=threading.Thread(target=stop_event.wait, daemon=True),
        group_stream_ids=group_stream_ids,
        group_cameras=(),
    )


def _fake_multi_runtime(specs):
    stop_event = threading.Event()
    server = _FakeServer(stop_event)
    thread = threading.Thread(target=stop_event.wait, daemon=True)
    group_stream_ids = tuple(spec.stream_id for spec in specs)
    runtimes = [
        SimpleNamespace(
            spec=spec,
            camera=_FakeCamera(),
            server=server,
            thread=thread,
            group_stream_ids=group_stream_ids,
            group_cameras=(),
        )
        for spec in specs
    ]
    return runtimes[0], runtimes


def test_hardware_camera_stream_spec_from_camera_info():
    spec = HardwareCameraStreamSpec.from_camera_info(
        {"name": "Anker PowerConf C200", "id": "/dev/video6"},
        index=2,
        resolution=(640, 480),
        fps=30,
        bitrate=4_000_000,
    )

    assert spec.device == "/dev/video6"
    assert spec.http_port == DEFAULT_HARDWARE_STREAM_PORT + 2
    assert spec.resolved_room_name == "anker-powerconf-c200-dev-video6"
    assert spec.bitrate == 4_000_000


def test_hardware_camera_stream_spec_from_realsense_info_records_depth_by_default():
    spec = HardwareCameraStreamSpec.from_camera_info(
        {
            "name": "Intel RealSense D435",
            "id": "123456",
            "camera_type": "realsense",
            "modalities": ("rgb", "depth"),
        },
        index=0,
    )

    assert spec.device == "123456"
    assert spec.camera_type == "realsense"
    assert spec.modalities == ("rgb", "depth")
    assert spec.record_depth is True


def test_hardware_camera_stream_spec_uses_packaged_profile_stream_settings():
    spec = HardwareCameraStreamSpec.from_camera_info(
        {
            "name": "Intel RealSense D415",
            "id": "211122063527",
            "camera_type": "realsense",
            "modalities": ("rgb", "depth"),
            "record_depth": True,
            "camera_profile": "realsense_d415_multiply",
            "stream_resolution": (1280, 720),
            "stream_fps": 30,
            "align_depth_to_color": True,
            "advanced_config_path": "/tmp/d415-close-range.json",
            "enable_confidence": True,
        },
        index=0,
        resolution=(640, 480),
        fps=15,
    )

    assert spec.resolution == (1280, 720)
    assert spec.fps == 30
    assert spec.camera_profile == "realsense_d415_multiply"
    assert spec.align_depth_to_color is True
    assert spec.advanced_config_path == "/tmp/d415-close-range.json"
    assert spec.enable_confidence is True


def test_hardware_camera_stream_spec_requires_detected_device_id():
    try:
        HardwareCameraStreamSpec.from_camera_info({"name": "Camera without id"}, index=0)
    except ValueError as exc:
        assert "explicit device id" in str(exc)
    else:
        raise AssertionError("Expected missing camera id to fail")


def test_manual_hardware_camera_stream_spec_accepts_explicit_livekit_fields():
    spec = HardwareCameraStreamSpec.manual(
        "/dev/video6",
        http_port=9000,
        room_name="hardware-camera",
        identity="hardware-camera",
    )

    assert spec.http_port == 9000
    assert spec.resolved_room_name == "hardware-camera"
    assert spec.resolved_identity == "hardware-camera"


def test_manual_hardware_camera_stream_spec_can_be_typed_as_realsense():
    spec = HardwareCameraStreamSpec.manual("123456", camera_type="realsense")

    assert spec.camera_type == "realsense"
    assert spec.modalities == ("rgb", "depth")
    assert spec.record_depth is True


def test_livekit_track_names_include_device_for_same_model_cameras():
    first = hardware_streams._make_track_name("Anker PowerConf C200", "/dev/video6", 0)
    second = hardware_streams._make_track_name("Anker PowerConf C200", "/dev/video9", 1)

    assert first != second
    assert first == "camera-anker-powerconf-c200-dev-video6-0"
    assert second == "camera-anker-powerconf-c200-dev-video9-1"


def test_hardware_stream_manager_starts_and_stops_stream(monkeypatch):
    manager = HardwareCameraStreamManager(lambda node_ip: (True, "ok"))
    spec = HardwareCameraStreamSpec.manual("/dev/video6")

    monkeypatch.setattr(hardware_streams, "_is_port_available", lambda port: True)
    monkeypatch.setattr(hardware_streams, "_wait_for_http_ready", lambda port: True)
    monkeypatch.setattr(manager, "_create_runtime", lambda spec, livekit_node_ip: _fake_runtime(spec))

    ok, message = manager.start_stream(spec)

    assert ok
    assert "streaming" in message
    status = manager.statuses()[0]
    assert status.device == "/dev/video6"
    assert status.running
    assert status.frame_count == 12
    assert manager.active_cameras()[0][0] == spec

    manager.stop_all()
    assert manager.statuses() == []


def test_hardware_stream_manager_rejects_empty_selection():
    manager = HardwareCameraStreamManager(lambda node_ip: (True, "ok"))

    ok, message = manager.start_streams([])

    assert not ok
    assert message == "No hardware camera streams selected"


def test_hardware_stream_manager_rejects_duplicate_physical_devices():
    manager = HardwareCameraStreamManager(lambda node_ip: (True, "ok"))
    first = HardwareCameraStreamSpec.manual("/dev/video6", http_port=8080)
    second = HardwareCameraStreamSpec.manual("/dev/video6", http_port=8081)

    ok, message = manager.start_streams([first, second])

    assert not ok
    assert "Duplicate hardware camera selection" in message
    statuses = manager.statuses()
    assert statuses
    assert all(status.last_error == message for status in statuses)


def test_hardware_stream_manager_rejects_duplicate_ports(monkeypatch):
    manager = HardwareCameraStreamManager(lambda node_ip: (True, "ok"))
    first = HardwareCameraStreamSpec.manual("/dev/video6")
    second = HardwareCameraStreamSpec.manual("/dev/video0")

    monkeypatch.setattr(hardware_streams, "_is_port_available", lambda port: True)
    monkeypatch.setattr(hardware_streams, "_wait_for_http_ready", lambda port: True)
    monkeypatch.setattr(manager, "_create_runtime", lambda spec, livekit_node_ip: _fake_runtime(spec))

    ok, _ = manager.start_stream(first)
    assert ok

    ok, message = manager.start_stream(second)
    assert not ok
    assert "already assigned" in message

    manager.stop_all()


def test_hardware_stream_manager_attempts_all_selected_streams(monkeypatch):
    manager = HardwareCameraStreamManager(lambda node_ip: (True, "ok"))
    first = HardwareCameraStreamSpec.from_camera_info(
        {"name": "RealSense RGB", "id": "/dev/video0"},
        index=0,
    )
    second = HardwareCameraStreamSpec.from_camera_info(
        {"name": "RealSense Depth", "id": "/dev/video2"},
        index=1,
    )
    third = HardwareCameraStreamSpec.from_camera_info(
        {"name": "Anker PowerConf C200", "id": "/dev/video6"},
        index=2,
    )

    monkeypatch.setattr(hardware_streams, "_is_port_available", lambda port: True)
    monkeypatch.setattr(hardware_streams, "_wait_for_http_ready", lambda port: True)

    def create_multi_runtime(specs, livekit_node_ip):
        primary, runtimes = _fake_multi_runtime(specs)
        for runtime in runtimes:
            manager._streams[runtime.spec.stream_id] = runtime
        return primary

    monkeypatch.setattr(manager, "_create_multi_runtime", create_multi_runtime)

    ok, message = manager.start_streams([first, second, third])

    assert ok
    assert "RealSense RGB streaming on port 8080" in message

    statuses = manager.statuses()
    assert [status.stream_id for status in statuses] == [
        first.stream_id,
        second.stream_id,
        third.stream_id,
    ]
    assert [status.running for status in statuses] == [True, True, True]

    manager.stop_all()
    assert manager.statuses() == []


def test_hardware_stream_manager_multi_stream_failure_is_all_or_nothing(monkeypatch):
    manager = HardwareCameraStreamManager(lambda node_ip: (True, "ok"))
    first = HardwareCameraStreamSpec.from_camera_info(
        {"name": "RealSense RGB", "id": "/dev/video0"},
        index=0,
    )
    second = HardwareCameraStreamSpec.from_camera_info(
        {"name": "RealSense Depth", "id": "/dev/video2"},
        index=1,
    )

    monkeypatch.setattr(hardware_streams, "_is_port_available", lambda port: True)
    monkeypatch.setattr(hardware_streams, "_wait_for_http_ready", lambda port: True)
    monkeypatch.setattr(
        manager,
        "_create_multi_runtime",
        lambda specs, livekit_node_ip: (_ for _ in ()).throw(RuntimeError("capture device busy")),
    )

    ok, message = manager.start_streams([first, second])

    assert not ok
    assert message == "capture device busy"
    statuses = manager.statuses()
    assert [status.running for status in statuses] == [False, False]
    assert [status.last_error for status in statuses] == ["capture device busy", "capture device busy"]


def test_hardware_stream_manager_reports_no_publish_frame_diagnostics(monkeypatch):
    manager = HardwareCameraStreamManager(lambda node_ip: (True, "ok"))
    spec = HardwareCameraStreamSpec.manual("/dev/video6")
    camera = _NoFrameCamera()

    monkeypatch.setattr(hardware_streams, "_is_port_available", lambda port: True)
    monkeypatch.setattr(hardware_streams, "_wait_for_http_ready", lambda port: True)
    monkeypatch.setattr(hardware_streams, "_wait_for_first_frame", lambda camera: False)

    def create_runtime(spec, livekit_node_ip):
        stop_event = threading.Event()
        return SimpleNamespace(
            spec=spec,
            camera=camera,
            server=_FakeServer(stop_event),
            thread=threading.Thread(target=stop_event.wait, daemon=True),
            group_stream_ids=(),
            group_cameras=(),
        )

    monkeypatch.setattr(manager, "_create_runtime", create_runtime)

    ok, message = manager.start_stream(spec)

    assert not ok
    assert "opened but did not publish frames" in message
    assert "3 capture drops" in message
    assert camera.disconnected is True
