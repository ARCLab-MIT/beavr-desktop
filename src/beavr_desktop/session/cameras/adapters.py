from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

logger = logging.getLogger(__name__)

CAMERA_TYPE_OPENCV = "opencv"
CAMERA_TYPE_REALSENSE = "realsense"
MODALITY_RGB = "rgb"
MODALITY_DEPTH = "depth"


class HardwareCameraAdapter(Protocol):
    """Small camera interface shared by LiveKit streaming and dataset recording."""

    camera_type: str
    device: int | str
    record_depth: bool

    @property
    def supports_depth(self) -> bool: ...

    @property
    def stats(self) -> Any: ...

    @property
    def width(self) -> int | None: ...

    @property
    def height(self) -> int | None: ...

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def async_read(self, timeout_ms: float = 200) -> np.ndarray | None: ...

    def get_frame_data(self, timeout_ms: float = 200) -> Any | None: ...

    def async_read_frameset(self, timeout_ms: float = 200) -> Any | None: ...

    def read_depth(self, timeout_ms: int = 200) -> np.ndarray: ...


@dataclass(frozen=True)
class CameraAdapterConfig:
    camera_type: str
    device: int | str
    resolution: tuple[int, int]
    fps: int
    fourcc: str | None = "MJPG"
    record_depth: bool = False
    align_depth_to_color: bool = False
    advanced_config_path: str | None = None
    enable_confidence: bool = True


class OpenCVCameraAdapter:
    """RGB-only adapter for OpenCV/V4L2 cameras."""

    camera_type = CAMERA_TYPE_OPENCV

    def __init__(self, config: CameraAdapterConfig):
        self._adapter_config = config
        self.device = config.device
        self.record_depth = False
        self._camera: Any | None = None

    @property
    def supports_depth(self) -> bool:
        return False

    @property
    def stats(self) -> Any:
        return self._camera.stats if self._camera is not None else None

    @property
    def width(self) -> int | None:
        return getattr(self._camera, "width", self._adapter_config.resolution[0])

    @property
    def height(self) -> int | None:
        return getattr(self._camera, "height", self._adapter_config.resolution[1])

    def connect(self) -> None:
        from beavr_teleop.teleop.cameras import OpenCVCamera, OpenCVCameraConfig

        self._camera = OpenCVCamera(
            OpenCVCameraConfig(
                index_or_path=self.device,
                width=self._adapter_config.resolution[0],
                height=self._adapter_config.resolution[1],
                fps=self._adapter_config.fps,
                fourcc=self._adapter_config.fourcc,
            )
        )
        self._camera.connect()

    def disconnect(self) -> None:
        if self._camera is not None:
            self._camera.disconnect()
            self._camera = None

    def async_read(self, timeout_ms: float = 200) -> np.ndarray | None:
        if self._camera is None:
            return None
        return self._camera.async_read(timeout_ms=timeout_ms)

    def get_frame_data(self, timeout_ms: float = 200) -> Any | None:
        if self._camera is None:
            return None
        frame_data = self._camera.get_frame_data(timeout_ms=0)
        if frame_data is None:
            self._camera.async_read(timeout_ms=timeout_ms)
            frame_data = self._camera.get_frame_data(timeout_ms=0)
        return frame_data

    def read_depth(self, timeout_ms: int = 200) -> np.ndarray:
        raise RuntimeError("OpenCV cameras do not provide raw depth frames")

    def async_read_frameset(self, timeout_ms: float = 200) -> Any | None:
        return None


class RealSenseCameraAdapter:
    """RGB + raw depth adapter backed by the RealSense SDK."""

    camera_type = CAMERA_TYPE_REALSENSE

    def __init__(self, config: CameraAdapterConfig):
        self._adapter_config = config
        self.device = str(config.device)
        self.record_depth = bool(config.record_depth)
        self._camera: Any | None = None

    @property
    def supports_depth(self) -> bool:
        return self.record_depth

    @property
    def stats(self) -> Any:
        return self._camera.stats if self._camera is not None else None

    @property
    def width(self) -> int | None:
        return getattr(self._camera, "width", self._adapter_config.resolution[0])

    @property
    def height(self) -> int | None:
        return getattr(self._camera, "height", self._adapter_config.resolution[1])

    def connect(self) -> None:
        from beavr_teleop.teleop.cameras import RealSenseCamera, RealSenseCameraConfig

        self._camera = RealSenseCamera(
            RealSenseCameraConfig(
                serial_number_or_name=self.device,
                width=self._adapter_config.resolution[0],
                height=self._adapter_config.resolution[1],
                fps=self._adapter_config.fps,
                use_depth=self.record_depth,
                align_depth_to_color=self._adapter_config.align_depth_to_color,
                advanced_config_path=self._adapter_config.advanced_config_path,
                enable_confidence=self._adapter_config.enable_confidence,
            )
        )
        self._camera.connect()

    def disconnect(self) -> None:
        if self._camera is not None:
            self._camera.disconnect()
            self._camera = None

    def async_read(self, timeout_ms: float = 200) -> np.ndarray | None:
        if self._camera is None:
            return None
        return self._camera.async_read(timeout_ms=timeout_ms)

    def get_frame_data(self, timeout_ms: float = 200) -> Any | None:
        if self._camera is None:
            return None
        frame_data = self._camera.get_frame_data(timeout_ms=0)
        if frame_data is None:
            self._camera.async_read(timeout_ms=timeout_ms)
            frame_data = self._camera.get_frame_data(timeout_ms=0)
        return frame_data

    def read_depth(self, timeout_ms: int = 200) -> np.ndarray:
        if self._camera is None:
            raise RuntimeError("RealSense camera is not connected")
        if not self.record_depth:
            raise RuntimeError("RealSense depth recording is disabled for this camera")
        depth = np.asarray(self._camera.read_depth(timeout_ms=timeout_ms))
        if depth.ndim != 2:
            raise RuntimeError(f"RealSense depth frame must be 2D, got shape {depth.shape}")
        if depth.dtype != np.uint16:
            depth = depth.astype(np.uint16, copy=False)
        return np.ascontiguousarray(depth)

    def async_read_frameset(self, timeout_ms: float = 200) -> Any | None:
        if self._camera is None:
            return None
        return self._camera.async_read_frameset(timeout_ms=timeout_ms)


def normalize_camera_type(camera_type: Any) -> str:
    raw = str(camera_type or CAMERA_TYPE_OPENCV).strip().lower().replace("-", "_")
    if raw in {CAMERA_TYPE_REALSENSE, "real_sense", "intel_realsense"}:
        return CAMERA_TYPE_REALSENSE
    return CAMERA_TYPE_OPENCV


def create_camera_adapter(
    *,
    camera_type: str,
    device: int | str,
    resolution: tuple[int, int],
    fps: int,
    fourcc: str | None = "MJPG",
    record_depth: bool = False,
    align_depth_to_color: bool = False,
    advanced_config_path: str | None = None,
    enable_confidence: bool = True,
) -> HardwareCameraAdapter:
    config = CameraAdapterConfig(
        camera_type=normalize_camera_type(camera_type),
        device=device,
        resolution=resolution,
        fps=fps,
        fourcc=fourcc,
        record_depth=record_depth,
        align_depth_to_color=align_depth_to_color,
        advanced_config_path=advanced_config_path,
        enable_confidence=enable_confidence,
    )
    if config.camera_type == CAMERA_TYPE_REALSENSE:
        return RealSenseCameraAdapter(config)
    return OpenCVCameraAdapter(config)


def discover_hardware_cameras(include_builtin: bool = False) -> list[dict[str, Any]]:
    """Discover typed hardware cameras, preferring SDK RealSense entries over V4L2 nodes."""

    realsense_cameras = _discover_realsense_cameras()
    opencv_cameras = _discover_opencv_cameras(include_builtin=include_builtin)
    if realsense_cameras:
        opencv_cameras = [camera for camera in opencv_cameras if not _looks_like_realsense_v4l2(camera)]
    return realsense_cameras + opencv_cameras


def _discover_realsense_cameras() -> list[dict[str, Any]]:
    try:
        from beavr_teleop.teleop.cameras import RealSenseCamera

        discovered = RealSenseCamera.find_cameras()
    except Exception as exc:
        logger.debug("RealSense SDK camera discovery unavailable: %s", exc)
        return []

    cameras: list[dict[str, Any]] = []
    for camera in discovered:
        camera_id = camera.get("id")
        if camera_id in (None, ""):
            continue
        info = dict(camera)
        info["id"] = str(camera_id)
        info["type"] = "RealSense"
        info["camera_type"] = CAMERA_TYPE_REALSENSE
        info["stable_id"] = str(camera_id)
        info["backend_api"] = "RealSense SDK"
        info["modalities"] = (MODALITY_RGB, MODALITY_DEPTH)
        info["record_depth"] = True
        info.update(_default_realsense_profile_fields(info))
        cameras.append(info)
    return cameras


def _default_realsense_profile_fields(camera: dict[str, Any]) -> dict[str, Any]:
    name = str(camera.get("name") or "")
    if "D415" not in name.upper():
        return {}

    try:
        from beavr_configs.cameras import load_hardware_camera_profile, resolve_camera_resource

        profile = load_hardware_camera_profile("realsense_d415_multiply")
        stream = profile.stream or profile.color
        fields: dict[str, Any] = {
            "camera_profile": profile.name,
            "align_depth_to_color": profile.align_depth_to_color,
            "record_depth": profile.use_depth,
            "enable_confidence": True,
        }
        if stream is not None:
            fields["stream_resolution"] = (stream.width, stream.height)
            fields["stream_fps"] = stream.fps
        if profile.preset_resource:
            fields["advanced_config_path"] = str(resolve_camera_resource(profile.preset_resource))
        return fields
    except Exception as exc:
        logger.debug("Could not load default RealSense hardware profile for %s: %s", name, exc)
        return {}


def _discover_opencv_cameras(include_builtin: bool = False) -> list[dict[str, Any]]:
    try:
        from beavr_teleop.teleop.cameras import OpenCVCamera

        discovered = OpenCVCamera.find_cameras(include_builtin=include_builtin)
    except Exception as exc:
        logger.debug("OpenCV camera discovery unavailable: %s", exc)
        return []

    cameras: list[dict[str, Any]] = []
    for camera in discovered:
        info = dict(camera)
        info["camera_type"] = CAMERA_TYPE_OPENCV
        info["modalities"] = (MODALITY_RGB,)
        info["record_depth"] = False
        cameras.append(info)
    return cameras


def _looks_like_realsense_v4l2(camera: dict[str, Any]) -> bool:
    text = " ".join(
        str(camera.get(key, "")) for key in ("name", "id", "device_path", "stable_id", "backend_api")
    ).lower()
    if "realsense" in text:
        return True
    return "intel" in text and "depth" in text
