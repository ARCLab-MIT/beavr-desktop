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


class _FakeServer:
    def __init__(self, stop_event):
        self._stop_event = stop_event

    def request_shutdown(self):
        self._stop_event.set()


def _fake_runtime(spec):
    stop_event = threading.Event()
    return SimpleNamespace(
        spec=spec,
        camera=_FakeCamera(),
        server=_FakeServer(stop_event),
        thread=threading.Thread(target=stop_event.wait, daemon=True),
    )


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

    manager.stop_all()
    assert manager.statuses() == []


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

    def create_runtime(spec, livekit_node_ip):
        if spec.stream_id == second.stream_id:
            raise RuntimeError("capture device busy")
        return _fake_runtime(spec)

    monkeypatch.setattr(hardware_streams, "_is_port_available", lambda port: True)
    monkeypatch.setattr(hardware_streams, "_wait_for_http_ready", lambda port: True)
    monkeypatch.setattr(manager, "_create_runtime", create_runtime)

    ok, message = manager.start_streams([first, second, third])

    assert not ok
    assert "Started 2/3" in message

    statuses = manager.statuses()
    assert [status.stream_id for status in statuses] == [
        first.stream_id,
        second.stream_id,
        third.stream_id,
    ]
    assert [status.running for status in statuses] == [True, False, True]
    assert statuses[1].last_error == "capture device busy"

    manager.stop_all()
    assert manager.statuses() == []
