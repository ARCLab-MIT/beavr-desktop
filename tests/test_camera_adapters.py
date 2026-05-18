from beavr_desktop.session.cameras import adapters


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
