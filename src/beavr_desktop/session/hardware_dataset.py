from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from beavr_configs.core.enums import ControlMode, HandSide, InputDevice
from beavr_configs.desktop.defaults import DEFAULT_DESKTOP_HOST
from beavr_configs.robots import load_robot_config
from beavr_configs.teleop.definitions import CONTROL_MODE_STATE_TYPE, ROBOT_STATE, STATE_SERIALIZER_MAP
from beavr_configs.teleop.protocol import TeleopPortFormulas

logger = logging.getLogger(__name__)

RecorderFactory = Callable[..., Any]
SubscriberFactory = Callable[..., Any]


@dataclass(frozen=True)
class HardwareCameraSource:
    """Camera handle and dataset feature name for hardware recording."""

    name: str
    label: str
    camera: Any
    image_size: tuple[int, int]
    record_depth: bool = False
    depth_name: str | None = None
    depth_size: tuple[int, int] | None = None
    depth_metadata: dict[str, Any] | None = None
    record_depth_video: bool = False
    depth_video_name: str | None = None


@dataclass
class _RobotSignal:
    robot_id: str
    dim: int
    state_subscriber: Any
    action_subscriber: Any
    last_state: np.ndarray | None = None
    last_action: np.ndarray | None = None


def make_camera_feature_name(stream_id: str, fallback: str = "camera") -> str:
    """Make a LeRobot-safe camera feature suffix from a stream id."""
    raw = stream_id or fallback
    name = re.sub(r"[^a-zA-Z0-9_]+", "_", raw).strip("_").lower()
    if not name:
        name = "camera"
    if name[0].isdigit():
        name = f"camera_{name}"
    return name


class HardwareDatasetRecorder:
    """Record a hardware teleop session into LeRobot dataset format."""

    def __init__(
        self,
        *,
        dataset_dir: str | Path,
        robot_names: list[str],
        laterality: HandSide,
        camera_sources: list[HardwareCameraSource],
        fps: int = 30,
        repo_id: str | None = None,
        resume: bool = False,
        teleop_host: str | None = None,
        input_device: str | InputDevice | None = None,
        recorder_factory: RecorderFactory | None = None,
        subscriber_factory: SubscriberFactory | None = None,
    ):
        self._dataset_dir = Path(dataset_dir)
        self._robot_names = list(robot_names)
        self._laterality = laterality
        self._camera_sources = list(camera_sources)
        self._fps = max(1, int(fps))
        self._repo_id = repo_id
        self._resume = resume
        self._teleop_host = teleop_host or DEFAULT_DESKTOP_HOST
        self._input_device = _coerce_input_device(input_device)
        self._recorder_factory = recorder_factory or _default_recorder_factory
        self._subscriber_factory = subscriber_factory or _default_subscriber_factory

        self._recorder: Any | None = None
        self._robot_signals: list[_RobotSignal] = []
        self._recording_thread: threading.Thread | None = None
        self._active = False
        self._started_at: float | None = None
        self._frame_count = 0
        self._skipped_frame_count = 0
        self._last_error: str | None = None

    @property
    def dataset_dir(self) -> Path:
        return self._dataset_dir

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        if self._active:
            return

        self._last_error = None
        self._frame_count = 0
        self._skipped_frame_count = 0
        self._robot_signals = self._build_robot_signals()
        if not self._robot_signals:
            raise ValueError("No robot signals available for hardware dataset recording")

        camera_names = self._camera_feature_names()
        image_size = self._camera_sources[0].image_size if self._camera_sources else (480, 640)
        extra_features = self._build_extra_features()
        state_dim = sum(signal.dim for signal in self._robot_signals)
        action_dim = state_dim
        robot_info = [(signal.robot_id, signal.dim) for signal in self._robot_signals]
        robot_type = "_".join(signal.robot_id for signal in self._robot_signals) or "hardware"

        try:
            self._recorder = self._recorder_factory(
                state_dim=state_dim,
                action_dim=action_dim,
                dataset_dir=self._dataset_dir,
                repo_id=self._repo_id,
                robot_type=robot_type,
                fps=self._fps,
                camera_names=camera_names,
                image_size=image_size,
                extra_features=extra_features,
                robot_info=robot_info,
                resume=self._resume,
            )
            self._recorder.start_episode(1)
            self._active = True
            self._started_at = time.monotonic()
            self._recording_thread = threading.Thread(
                target=self._recording_loop,
                name="HardwareDatasetRecorder",
                daemon=True,
            )
            self._recording_thread.start()
        except Exception:
            self._stop_subscribers()
            self._robot_signals = []
            raise

    def stop(self) -> None:
        self._active = False
        if self._recording_thread is not None:
            self._recording_thread.join(timeout=5.0)
            if self._recording_thread.is_alive():
                logger.warning("Hardware dataset recorder thread did not stop cleanly")
            self._recording_thread = None

        self._stop_subscribers()

        if self._recorder is not None:
            self._recorder.finalize()
            self._recorder = None

        self._started_at = None

    def status(self) -> dict[str, Any]:
        elapsed_s = time.monotonic() - self._started_at if self._started_at is not None else 0.0
        queue_size = getattr(self._recorder, "queue_size", 0) if self._recorder is not None else 0
        return {
            "active": self._active,
            "dataset_dir": str(self._dataset_dir),
            "frame_count": self._frame_count,
            "skipped_frame_count": self._skipped_frame_count,
            "elapsed_s": elapsed_s,
            "fps": self._frame_count / elapsed_s if elapsed_s > 0 else 0.0,
            "queue_size": queue_size,
            "camera_count": len(self._camera_sources),
            "robot_count": len(self._robot_signals),
            "last_error": self._last_error,
        }

    def _build_robot_signals(self) -> list[_RobotSignal]:
        signals: list[_RobotSignal] = []
        for robot_index, robot_name in enumerate(self._robot_names):
            config = load_robot_config(robot_name)
            control_mode = _resolve_control_mode(config)
            state_type = CONTROL_MODE_STATE_TYPE[control_mode]
            serializer = STATE_SERIALIZER_MAP[state_type]
            dim = _infer_signal_dim(config, control_mode)

            for side in _active_sides(self._laterality):
                ports = TeleopPortFormulas.get_operator_port_bundle(
                    robot_index,
                    side,
                    self._input_device,
                )
                robot_id = config.id
                if robot_id is not None:
                    from dataclasses import replace

                    robot_id = replace(robot_id, side=side)
                    robot_label = robot_id.full_id
                else:
                    robot_label = f"{robot_name}_{side.name}"

                signals.append(
                    _RobotSignal(
                        robot_id=robot_label,
                        dim=dim,
                        state_subscriber=self._subscriber_factory(
                            self._teleop_host,
                            ports.int_to_ops_port,
                            ROBOT_STATE,
                            serializer=serializer,
                        ),
                        action_subscriber=self._subscriber_factory(
                            self._teleop_host,
                            ports.ops_to_int_port,
                            ROBOT_STATE,
                            serializer=serializer,
                        ),
                    )
                )
        return signals

    def _recording_loop(self) -> None:
        assert self._recorder is not None
        period_s = 1.0 / self._fps
        next_sample_at = time.monotonic()

        while self._active:
            now = time.monotonic()
            if now < next_sample_at:
                time.sleep(min(0.02, next_sample_at - now))
                continue
            if now - next_sample_at > period_s:
                next_sample_at = now
            else:
                next_sample_at += period_s

            try:
                state = self._collect_signal_vector("state")
                action = self._collect_signal_vector("action")
                images, extras = self._collect_camera_observations()
                if state is None or action is None or images is None or extras is None:
                    self._skipped_frame_count += 1
                    continue

                self._recorder.add_frame(state=state, action=action, images=images, extras=extras)
                self._frame_count += 1
            except Exception as exc:
                self._last_error = str(exc)
                logger.exception("Hardware dataset recording failed")
                self._active = False
                break

    def _collect_signal_vector(self, kind: str) -> np.ndarray | None:
        vectors: list[np.ndarray] = []
        for signal in self._robot_signals:
            subscriber = signal.state_subscriber if kind == "state" else signal.action_subscriber
            cached_value = signal.last_state if kind == "state" else signal.last_action

            vector = _message_to_array(subscriber.receive())
            if vector is None:
                vector = cached_value
            if vector is None:
                return None

            vector = _fit_vector(vector, signal.dim)
            if kind == "state":
                signal.last_state = vector
            else:
                signal.last_action = vector
            vectors.append(vector)

        if not vectors:
            return None
        return np.concatenate(vectors).astype(np.float32, copy=False)

    def _collect_images(self) -> dict[str, np.ndarray] | None:
        if not self._camera_sources:
            return {}

        target_h, target_w = self._camera_sources[0].image_size
        images: dict[str, np.ndarray] = {}
        for source in self._camera_sources:
            frame = source.camera.async_read(timeout_ms=50)
            if frame is None:
                return None

            image = np.asarray(frame)
            if image.ndim != 3 or image.shape[2] != 3:
                return None
            if image.dtype != np.uint8:
                image = np.clip(image, 0, 255).astype(np.uint8)
            if image.shape[:2] != (target_h, target_w):
                import cv2

                image = cv2.resize(image, (target_w, target_h), interpolation=cv2.INTER_AREA)
            images[source.name] = np.ascontiguousarray(image)
        return images

    def _collect_camera_observations(
        self,
    ) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]] | tuple[None, None]:
        images = self._collect_images()
        if images is None:
            return None, None

        extras: dict[str, np.ndarray] = {}
        for source in self._camera_sources:
            if not source.record_depth:
                continue

            depth_image = self._read_depth_image(source)
            if depth_image is None:
                return None, None

            extras[_depth_feature_key(source)] = np.ascontiguousarray(depth_image)
            if source.record_depth_video:
                images[_depth_video_name(source)] = depth_to_heatmap_rgb(depth_image)
        return images, extras

    def _camera_feature_names(self) -> list[str]:
        camera_names: list[str] = []
        for source in self._camera_sources:
            camera_names.append(source.name)
            if source.record_depth and source.record_depth_video:
                camera_names.append(_depth_video_name(source))
        return camera_names

    def _build_extra_features(self) -> dict[str, dict[str, Any]]:
        features: dict[str, dict[str, Any]] = {}
        for source in self._camera_sources:
            if not source.record_depth:
                continue
            depth_size = source.depth_size or source.image_size
            feature = {
                "dtype": "uint16",
                "shape": depth_size,
                "names": ["height", "width"],
            }
            if source.depth_metadata:
                feature["info"] = dict(source.depth_metadata)
            features[_depth_feature_key(source)] = feature
        return features

    def _collect_extra_features(self) -> dict[str, np.ndarray] | None:
        extras: dict[str, np.ndarray] = {}
        for source in self._camera_sources:
            if not source.record_depth:
                continue
            depth_image = self._read_depth_image(source)
            if depth_image is None:
                return None
            extras[_depth_feature_key(source)] = np.ascontiguousarray(depth_image)
        return extras

    def _read_depth_image(self, source: HardwareCameraSource) -> np.ndarray | None:
        read_depth = getattr(source.camera, "read_depth", None)
        if read_depth is None:
            raise RuntimeError(f"{source.label} is configured for depth recording but has no read_depth()")

        depth = read_depth(timeout_ms=50)
        if depth is None:
            return None
        depth_image = np.asarray(depth)
        if depth_image.ndim != 2:
            raise RuntimeError(f"{source.label} depth frame must be 2D, got shape {depth_image.shape}")
        if depth_image.dtype != np.uint16:
            depth_image = depth_image.astype(np.uint16, copy=False)
        expected_size = source.depth_size or source.image_size
        if depth_image.shape != expected_size:
            raise RuntimeError(
                f"{source.label} depth frame shape {depth_image.shape} does not match {expected_size}"
            )
        return np.ascontiguousarray(depth_image)

    def _stop_subscribers(self) -> None:
        seen: set[int] = set()
        for signal in self._robot_signals:
            for subscriber in (signal.state_subscriber, signal.action_subscriber):
                if id(subscriber) in seen:
                    continue
                seen.add(id(subscriber))
                stop = getattr(subscriber, "stop", None)
                if stop is not None:
                    try:
                        stop()
                    except Exception as exc:
                        logger.warning("Error stopping hardware dataset subscriber: %s", exc)


def _default_recorder_factory(**kwargs: Any) -> Any:
    from beavr_sim.recording.dataset_recorder import DatasetRecorder

    return DatasetRecorder(**kwargs)


def _default_subscriber_factory(host: str, port: int, topic: str, *, serializer: Any) -> Any:
    from beavr_network.network.subscriber import ZMQSubscriber

    return ZMQSubscriber(host=host, port=port, topic=topic, serializer=serializer)


def _depth_name(source: HardwareCameraSource) -> str:
    return source.depth_name or source.name


def _depth_feature_key(source: HardwareCameraSource) -> str:
    return f"observation.depths.{_depth_name(source)}"


def _depth_video_name(source: HardwareCameraSource) -> str:
    return source.depth_video_name or f"{_depth_name(source)}.depth_heatmap"


def depth_to_heatmap_rgb(depth_image: np.ndarray) -> np.ndarray:
    """Convert raw uint16 Z16 depth into an RGB heatmap for video preview."""
    depth = np.asarray(depth_image)
    if depth.ndim != 2:
        raise ValueError(f"Depth heatmap source must be 2D, got shape {depth.shape}")

    valid = (depth > 0) & (depth < np.iinfo(np.uint16).max)
    normalized = np.zeros(depth.shape, dtype=np.float32)
    if np.any(valid):
        valid_depth = depth[valid].astype(np.float32, copy=False)
        near, far = np.percentile(valid_depth, (2, 98))
        if far <= near:
            far = near + 1.0
        normalized[valid] = np.clip((valid_depth - near) / (far - near), 0.0, 1.0)

    gray = (normalized * 255.0).astype(np.uint8)
    try:
        import cv2

        colormap = getattr(cv2, "COLORMAP_TURBO", cv2.COLORMAP_JET)
        heatmap_bgr = cv2.applyColorMap(gray, colormap)
        heatmap_rgb = cv2.cvtColor(heatmap_bgr, cv2.COLOR_BGR2RGB)
    except Exception:
        heatmap_rgb = np.stack([gray, gray, gray], axis=-1)

    heatmap_rgb[~valid] = 0
    return np.ascontiguousarray(heatmap_rgb, dtype=np.uint8)


def _active_sides(laterality: HandSide) -> list[HandSide]:
    sides: list[HandSide] = []
    if laterality in (HandSide.right, HandSide.bimanual):
        sides.append(HandSide.right)
    if laterality in (HandSide.left, HandSide.bimanual):
        sides.append(HandSide.left)
    return sides or [HandSide.right]


def _coerce_input_device(input_device: str | InputDevice | None) -> InputDevice:
    if isinstance(input_device, InputDevice):
        return input_device
    if input_device is None:
        return InputDevice.VR_HEADSET
    try:
        return InputDevice(str(input_device))
    except ValueError:
        try:
            return InputDevice[str(input_device).upper()]
        except KeyError:
            return InputDevice.VR_HEADSET


def _resolve_control_mode(config: Any) -> ControlMode:
    controller_mode = getattr(getattr(config, "controller", None), "control_mode", None)
    mode = controller_mode or getattr(config, "control_mode", ControlMode.joint)
    if isinstance(mode, ControlMode):
        return mode
    try:
        return ControlMode[str(mode).lower()]
    except KeyError:
        return ControlMode.joint


def _infer_signal_dim(config: Any, control_mode: ControlMode) -> int:
    if control_mode == ControlMode.cartesian:
        return 16

    actuator_count = int(getattr(config, "actuator_count", 0) or 0)
    if actuator_count > 0:
        return actuator_count

    adapter = getattr(getattr(getattr(config, "controller", None), "params", None), "adapter_config", None)
    for attr in ("joint_mapping", "motor_ids", "home_position"):
        value = getattr(adapter, attr, None) if adapter is not None else None
        if value:
            return len(value)

    init_qpos = getattr(config, "init_qpos", None)
    if init_qpos:
        return len(init_qpos)

    raise ValueError(f"Could not infer actuator count for {getattr(config, 'robot_name', 'robot')}")


def _message_to_array(message: Any) -> np.ndarray | None:
    if message is None:
        return None

    if hasattr(message, "JointPositionsRadAsNumpy"):
        return _as_vector(message.JointPositionsRadAsNumpy())

    if hasattr(message, "HomoMatrixAsNumpy"):
        if not getattr(message, "HomoMatrixIsNone", lambda: False)():
            homo = _as_vector(message.HomoMatrixAsNumpy())
            if homo is not None:
                return homo

        position = (
            _as_vector(message.PositionMetersAsNumpy())
            if hasattr(message, "PositionMetersAsNumpy")
            and not getattr(message, "PositionMetersIsNone", lambda: True)()
            else None
        )
        quat = (
            _as_vector(message.OrientationQuatAsNumpy())
            if hasattr(message, "OrientationQuatAsNumpy")
            and not getattr(message, "OrientationQuatIsNone", lambda: True)()
            else None
        )
        if position is not None and quat is not None:
            return np.concatenate([position, quat]).astype(np.float32, copy=False)

    return None


def _as_vector(value: Any) -> np.ndarray | None:
    if value is None or isinstance(value, (int, float)):
        return None
    array = np.asarray(value, dtype=np.float32).reshape(-1)
    if array.size == 0:
        return None
    return array


def _fit_vector(vector: np.ndarray, dim: int) -> np.ndarray:
    vector = np.asarray(vector, dtype=np.float32).reshape(-1)
    if vector.size == dim:
        return vector
    if vector.size > dim:
        return vector[:dim]

    padded = np.zeros(dim, dtype=np.float32)
    padded[: vector.size] = vector
    return padded
