from types import SimpleNamespace

from beavr_configs.core.enums import HandSide
from beavr_configs.desktop.schemas import SessionConfig
from beavr_configs.sim.protocol import SceneId
from beavr_configs.sim.schemas import SimServerConfig

from beavr_desktop.session.orchestrator import SessionInfo
from beavr_desktop.ui.views.streaming_view import (
    _normalize_stream_host,
    _resolve_hardware_camera_streams,
    _resolve_sim_camera_streams,
    _stream_url_for_port,
)


def test_session_info_tracks_multi_stream_sim_config():
    sim_config = SimServerConfig(
        enable_streaming=True,
        stream_port=8090,
        stream_camera="overhead",
        stream_cameras=["overhead", "wrist"],
        stream_ports=[8090, 8091],
    )
    session_config = SessionConfig(
        robot_names=["arm_xarm7"],
        scene=SceneId.HELLO_WORLD,
        laterality=HandSide.right,
        sim=sim_config,
    )

    info = SessionInfo.from_config(session_config)

    assert info.streaming_enabled is True
    assert info.stream_port == 8090
    assert info.stream_cameras == ["overhead", "wrist"]
    assert info.stream_ports == [8090, 8091]


def test_session_info_tracks_legacy_single_stream_camera():
    sim_config = SimServerConfig(
        enable_streaming=True,
        stream_camera="overhead",
    )
    session_config = SessionConfig(
        robot_names=["arm_xarm7"],
        scene=SceneId.HELLO_WORLD,
        sim=sim_config,
    )

    info = SessionInfo.from_config(session_config)

    assert info.stream_cameras == ["overhead"]


def test_resolve_sim_camera_streams_uses_sequential_ports():
    status = SimpleNamespace(
        info=SimpleNamespace(
            streaming_enabled=True,
            stream_cameras=["overhead", "wrist"],
            stream_port=8080,
            stream_host=None,
            stream_ports=[],
        )
    )

    streams = _resolve_sim_camera_streams(status)

    assert [stream.label for stream in streams] == ["overhead", "wrist"]
    assert [stream.http_port for stream in streams] == [8080, 8081]
    assert [stream.stream_url for stream in streams] == [
        "http://localhost:8080",
        "http://localhost:8081",
    ]


def test_resolve_sim_camera_streams_uses_advertised_host():
    status = SimpleNamespace(
        info=SimpleNamespace(
            streaming_enabled=True,
            stream_cameras=["overhead", "wrist"],
            stream_port=8080,
            stream_host="100.103.79.98",
            stream_ports=[],
        )
    )

    streams = _resolve_sim_camera_streams(status)

    assert [stream.stream_url for stream in streams] == [
        "http://100.103.79.98:8080",
        "http://100.103.79.98:8081",
    ]


def test_normalize_stream_host_accepts_url_values():
    assert _normalize_stream_host("ws://100.103.79.98:7880") == "100.103.79.98"
    assert _normalize_stream_host("0.0.0.0") == "localhost"


def test_stream_url_for_port_uses_advertised_host():
    assert _stream_url_for_port(8080, "100.103.79.98") == "http://100.103.79.98:8080"
    assert _stream_url_for_port(8080, None) == "http://localhost:8080"


def test_resolve_hardware_camera_streams_uses_advertised_host():
    statuses = [
        SimpleNamespace(
            stream_id="camera-0",
            label="Camera 0",
            device="/dev/video0",
            http_port=8080,
            running=True,
            last_error=None,
        ),
        SimpleNamespace(
            stream_id="camera-1",
            label="Camera 1",
            device="/dev/video1",
            http_port=8081,
            running=True,
            last_error=None,
        ),
    ]

    streams = _resolve_hardware_camera_streams(statuses, "100.103.79.98")

    assert [stream.stream_url for stream in streams] == [
        "http://100.103.79.98:8080",
        "http://100.103.79.98:8081",
    ]


def test_resolve_sim_camera_streams_uses_explicit_ports():
    status = SimpleNamespace(
        info=SimpleNamespace(
            streaming_enabled=True,
            stream_cameras=["overhead", "wrist"],
            stream_port=8080,
            stream_host=None,
            stream_ports=[9000, 9001],
        )
    )

    streams = _resolve_sim_camera_streams(status)

    assert [stream.http_port for stream in streams] == [9000, 9001]


def test_resolve_sim_camera_streams_skips_disabled_streaming():
    status = SimpleNamespace(
        info=SimpleNamespace(
            streaming_enabled=False,
            stream_cameras=["overhead", "wrist"],
            stream_port=8080,
            stream_host=None,
            stream_ports=[],
        )
    )

    assert _resolve_sim_camera_streams(status) == []
