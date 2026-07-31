from contextlib import nullcontext

import beavr_desktop.ui.sidebar.streaming_config as streaming_config
from beavr_desktop.ui.sidebar.streaming_config import (
    _camera_options,
    _hardware_camera_role_defaults,
    _prioritized_camera_ids,
)


def test_camera_options_hide_raw_realsense_serials_and_device_ids():
    cameras = [
        {
            "name": "Intel RealSense D415",
            "id": "211122063527",
            "camera_type": "realsense",
            "modalities": ("rgb", "depth"),
        },
        {
            "name": "Anker PowerConf C200",
            "id": "/dev/video6",
            "camera_type": "opencv",
            "modalities": ("rgb",),
        },
    ]

    labels = list(_camera_options(cameras))

    assert labels == ["Intel RealSense D415 (RealSense, RGB + depth)", "Anker PowerConf C200 (OPENCV, RGB)"]
    assert "211122063527" not in " ".join(labels)
    assert "/dev/video6" not in " ".join(labels)


def test_camera_options_disambiguate_duplicate_compact_labels_without_device_ids():
    cameras = [
        {
            "name": "Intel RealSense D415",
            "id": "111",
            "camera_type": "realsense",
            "modalities": ("rgb", "depth"),
        },
        {
            "name": "Intel RealSense D415",
            "id": "222",
            "camera_type": "realsense",
            "modalities": ("rgb", "depth"),
        },
    ]

    labels = list(_camera_options(cameras))

    assert labels == [
        "Intel RealSense D415 (RealSense, RGB + depth) #1",
        "Intel RealSense D415 (RealSense, RGB + depth) #2",
    ]


def test_hardware_camera_role_defaults_prioritize_depth_and_autofill_all_cameras():
    cameras = [
        {
            "name": "Anker PowerConf C200",
            "id": "/dev/video6",
            "camera_type": "opencv",
            "modalities": ("rgb",),
        },
        {
            "name": "Intel RealSense D415",
            "id": "211122063527",
            "camera_type": "realsense",
            "modalities": ("rgb", "depth"),
        },
        {
            "name": "Anker PowerConf C200",
            "id": "/dev/video9",
            "camera_type": "opencv",
            "modalities": ("rgb",),
        },
    ]

    assert _prioritized_camera_ids(cameras) == ["211122063527", "/dev/video6", "/dev/video9"]

    primary_id, secondary_id, extra_ids = _hardware_camera_role_defaults(cameras)

    assert primary_id == "211122063527"
    assert secondary_id == "/dev/video6"
    assert extra_ids == ["/dev/video9"]


def test_hardware_camera_role_defaults_allow_one_camera():
    cameras = [
        {
            "name": "Intel RealSense D415",
            "id": "211122063527",
            "camera_type": "realsense",
            "modalities": ("rgb", "depth"),
        }
    ]

    primary_id, secondary_id, extra_ids = _hardware_camera_role_defaults(cameras)

    assert primary_id == "211122063527"
    assert secondary_id is None
    assert extra_ids == []


def test_hardware_camera_role_defaults_preserve_existing_roles_when_available():
    cameras = [
        {"name": "Depth", "id": "depth", "camera_type": "realsense", "modalities": ("rgb", "depth")},
        {"name": "Left", "id": "left", "camera_type": "opencv", "modalities": ("rgb",)},
        {"name": "Right", "id": "right", "camera_type": "opencv", "modalities": ("rgb",)},
    ]

    primary_id, secondary_id, extra_ids = _hardware_camera_role_defaults(
        cameras,
        previous_primary_id="left",
        previous_secondary_id="right",
        previous_extra_ids=[],
    )

    assert primary_id == "left"
    assert secondary_id == "right"
    assert extra_ids == ["depth"]


def test_sim_defaults_to_camera_streaming(monkeypatch):
    """A new simulation session should expose its camera stream by default."""

    class FakeStreamlit:
        def divider(self):
            pass

        def subheader(self, _label):
            pass

        def toggle(self, _label, *, value, help):
            return value

        def info(self, _message):
            pass

        def checkbox(self, _label, *, value):
            return value

        def expander(self, _label, *, expanded):
            return nullcontext()

        def number_input(self, _label, *, value, step, help):
            return value

    monkeypatch.setattr(streaming_config, "st", FakeStreamlit())
    monkeypatch.setattr(
        streaming_config,
        "_render_camera_multiselect",
        lambda *args, **kwargs: ["overhead"],
    )
    monkeypatch.setattr(
        streaming_config,
        "_render_common_stream_settings",
        lambda **kwargs: (640, 480, 30, 8_000_000),
    )

    result = streaming_config.render_streaming_config(hardware_mode=False)

    assert result["enable_streaming"] is True
    assert result["use_viewer"] is False
