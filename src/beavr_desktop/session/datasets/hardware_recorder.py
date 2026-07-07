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
from beavr_configs.teleop.definitions import (
    CONTROL_MODE_STATE_TYPE,
    ROBOT_DIAGNOSTICS,
    ROBOT_STATE,
    STATE_SERIALIZER_MAP,
)
from beavr_configs.teleop.diagnostics import RobotCommandStatus
from beavr_configs.teleop.protocol import TeleopPortFormulas
from beavr_network.network.publisher import FlatBufferSerializer

from .finalization import DatasetFinalizationState, DatasetFinalizationStatus, write_finalization_status

logger = logging.getLogger(__name__)

RecorderFactory = Callable[..., Any]
SubscriberFactory = Callable[..., Any]
_STARTUP_TIMEOUT_S = 5.0
_CAMERA_STALE_FACTOR = 3.0
_MIN_CAMERA_STALE_MS = 100.0
_FPS_WARNING_WINDOW_S = 2.0
_FPS_WARNING_FACTOR = 0.9
_RECORDER_QUEUE_SECONDS = 60
_RECORDER_MIN_QUEUE_SIZE = 300


@dataclass(frozen=True)
class HardwareCameraSource:
    """Camera handle and dataset feature name for hardware recording."""

    name: str
    label: str
    camera: Any
    image_size: tuple[int, int]
    stream_id: str | None = None
    camera_type: str | None = None
    device: int | str | None = None
    fps: int | None = None
    calibration_metadata: dict[str, Any] | None = None
    record_depth: bool = False
    depth_name: str | None = None
    depth_size: tuple[int, int] | None = None
    depth_metadata: dict[str, Any] | None = None
    record_confidence: bool = False
    record_depth_video: bool = False
    depth_video_name: str | None = None


@dataclass
class _RobotSignal:
    robot_id: str
    dim: int
    state_subscriber: Any
    action_subscriber: Any
    diagnostics_subscriber: Any
    last_state: np.ndarray | None = None
    last_action: np.ndarray | None = None
    last_diagnostics: RobotCommandStatus | None = None


@dataclass(frozen=True)
class _SnapshotFrameData:
    image: np.ndarray
    timestamp_ns: int
    frame_id: int
    extras: dict[str, np.ndarray] | None = None


@dataclass
class _CameraTiming:
    age_ms: dict[str, float]
    reused: dict[str, int]
    stale: dict[str, int]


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
        self._finalization_thread: threading.Thread | None = None
        self._finalization_status = DatasetFinalizationStatus(
            state=DatasetFinalizationState.IDLE,
            dataset_dir=str(self._dataset_dir),
        )
        self._active = False
        self._started_at: float | None = None
        self._frame_count = 0
        self._skipped_frame_count = 0
        self._last_error: str | None = None
        self._camera_feature_names_cache = self._camera_feature_names()
        self._last_camera_images: dict[str, np.ndarray] = {}
        self._last_camera_depths: dict[str, np.ndarray] = {}
        self._last_camera_depth_frame_ids: dict[str, int] = {}
        self._last_camera_confidences: dict[str, np.ndarray] = {}
        self._last_camera_confidence_frame_ids: dict[str, int] = {}
        self._last_camera_frame_ids: dict[str, int] = {}
        self._last_camera_timestamps_ns: dict[str, int] = {}
        self._camera_reused_counts: dict[str, int] = {}
        self._camera_stale_counts: dict[str, int] = {}
        self._timing_invalid_count = 0
        self._schedule_lag_count = 0
        self._dropped_frame_count = 0
        self._startup_skip_count = 0
        self._last_loop_duration_ms = 0.0
        self._last_fps_warning_at = 0.0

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
        self._startup_skip_count = 0
        self._timing_invalid_count = 0
        self._schedule_lag_count = 0
        self._dropped_frame_count = 0
        self._last_loop_duration_ms = 0.0
        self._last_fps_warning_at = 0.0
        self._last_camera_images.clear()
        self._last_camera_depths.clear()
        self._last_camera_depth_frame_ids.clear()
        self._last_camera_confidences.clear()
        self._last_camera_confidence_frame_ids.clear()
        self._last_camera_frame_ids.clear()
        self._last_camera_timestamps_ns.clear()
        self._camera_reused_counts = dict.fromkeys(self._camera_feature_names_cache, 0)
        self._camera_stale_counts = dict.fromkeys(self._camera_feature_names_cache, 0)
        self._robot_signals = self._build_robot_signals()
        if not self._robot_signals:
            raise ValueError("No robot signals available for hardware dataset recording")

        camera_names = self._camera_feature_names_cache
        image_size = self._camera_sources[0].image_size if self._camera_sources else (480, 640)
        extra_features = self._build_extra_features()
        metadata = self._build_dataset_metadata()
        recorder_queue_size = max(_RECORDER_MIN_QUEUE_SIZE, self._fps * _RECORDER_QUEUE_SECONDS)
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
                metadata=metadata,
                robot_info=robot_info,
                resume=self._resume,
                max_queue_size=recorder_queue_size,
                drop_when_full=False,
                copy_on_add=False,
            )
            self._wait_for_startup_data()
            self._camera_reused_counts = dict.fromkeys(self._camera_feature_names_cache, 0)
            self._camera_stale_counts = dict.fromkeys(self._camera_feature_names_cache, 0)
            self._recorder.start_episode(1)
            self._set_finalization_status(
                DatasetFinalizationState.RECORDING,
                message="Recording hardware dataset frames",
                finalized_frames=0,
            )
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

    def stop(self, *, finalize_async: bool = False) -> None:
        self._active = False
        elapsed_s = time.monotonic() - self._started_at if self._started_at is not None else 0.0
        if self._recording_thread is not None:
            self._recording_thread.join(timeout=5.0)
            if self._recording_thread.is_alive():
                logger.warning("Hardware dataset recorder thread did not stop cleanly")
            self._recording_thread = None

        self._stop_subscribers()
        self._log_recording_summary(elapsed_s)
        self._started_at = None

        if self._recorder is None:
            self._set_finalization_status(
                DatasetFinalizationState.COMPLETE,
                message="No recorder was active",
                finalized_frames=self._frame_count,
            )
            return

        self._set_finalization_status(
            DatasetFinalizationState.FINALIZING,
            message="Finalizing hardware dataset",
            finalized_frames=0,
        )
        if finalize_async:
            self._finalization_thread = threading.Thread(
                target=self._finalize_recorder,
                name="HardwareDatasetFinalizer",
                daemon=True,
            )
            self._finalization_thread.start()
            return

        self._finalize_recorder()

    def finalization_active(self) -> bool:
        return self._finalization_thread is not None and self._finalization_thread.is_alive()

    def wait_for_finalization(self, timeout: float | None = None) -> None:
        thread = self._finalization_thread
        if thread is None:
            return
        thread.join(timeout=timeout)

    def status(self) -> dict[str, Any]:
        elapsed_s = time.monotonic() - self._started_at if self._started_at is not None else 0.0
        queue_size = getattr(self._recorder, "queue_size", 0) if self._recorder is not None else 0
        dropped_frame_count = (
            getattr(self._recorder, "dropped_frame_count", self._dropped_frame_count)
            if self._recorder is not None
            else self._dropped_frame_count
        )
        return {
            "active": self._active,
            "dataset_dir": str(self._dataset_dir),
            "frame_count": self._frame_count,
            "skipped_frame_count": self._skipped_frame_count,
            "startup_skip_count": self._startup_skip_count,
            "elapsed_s": elapsed_s,
            "fps": self._frame_count / elapsed_s if elapsed_s > 0 else 0.0,
            "target_fps": self._fps,
            "queue_size": queue_size,
            "dropped_frame_count": dropped_frame_count,
            "camera_count": len(self._camera_sources),
            "robot_count": len(self._robot_signals),
            "timing_invalid_count": self._timing_invalid_count,
            "schedule_lag_count": self._schedule_lag_count,
            "camera_reused_counts": dict(self._camera_reused_counts),
            "camera_stale_counts": dict(self._camera_stale_counts),
            "last_loop_duration_ms": self._last_loop_duration_ms,
            "last_error": self._last_error,
            "finalization_state": self._finalization_status.state.value,
            "finalization_active": self.finalization_active(),
            "finalization_message": self._finalization_status.message,
            "finalization_last_error": self._finalization_status.last_error,
            "finalized_frame_count": self._finalization_status.finalized_frames,
        }

    def _set_finalization_status(
        self,
        state: DatasetFinalizationState,
        *,
        message: str | None = None,
        last_error: str | None = None,
        finalized_frames: int | None = None,
    ) -> None:
        self._finalization_status = DatasetFinalizationStatus(
            state=state,
            dataset_dir=str(self._dataset_dir),
            captured_frames=self._frame_count,
            finalized_frames=self._frame_count if finalized_frames is None else finalized_frames,
            message=message,
            last_error=last_error,
        )
        write_finalization_status(self._dataset_dir, self._finalization_status)

    def _finalize_recorder(self) -> None:
        recorder = self._recorder
        if recorder is None:
            return
        try:
            recorder.finalize()
            self._dropped_frame_count = getattr(recorder, "dropped_frame_count", 0)
        except Exception as exc:
            self._set_finalization_status(
                DatasetFinalizationState.FAILED,
                message="Hardware dataset finalization failed",
                last_error=f"{type(exc).__name__}: {exc}",
                finalized_frames=0,
            )
            logger.exception("Hardware dataset finalization failed")
            return
        finally:
            self._recorder = None

        self._set_finalization_status(
            DatasetFinalizationState.COMPLETE,
            message="Hardware dataset finalized",
            finalized_frames=self._frame_count,
        )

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
                        diagnostics_subscriber=self._subscriber_factory(
                            self._teleop_host,
                            ports.int_to_ops_port,
                            ROBOT_DIAGNOSTICS,
                            serializer=FlatBufferSerializer(root_accessor=None),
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

            scheduled_at = next_sample_at
            next_sample_at += period_s
            loop_started_at = time.monotonic()
            schedule_lag_ms = max(0.0, (loop_started_at - scheduled_at) * 1000.0)

            try:
                state = self._collect_signal_vector("state")
                action = self._collect_signal_vector("action")
                images, extras, camera_timing = self._collect_camera_observations(timeout_ms=0)
                diagnostics = self._collect_motion_diagnostics()
                if state is None or action is None or images is None or extras is None:
                    self._skipped_frame_count += 1
                    continue
                extras.update(diagnostics)
                loop_duration_ms = (time.monotonic() - loop_started_at) * 1000.0
                self._last_loop_duration_ms = loop_duration_ms
                extras.update(
                    self._collect_timing_diagnostics(
                        sample_time_s=loop_started_at - (self._started_at or loop_started_at),
                        loop_duration_ms=loop_duration_ms,
                        schedule_lag_ms=schedule_lag_ms,
                        camera_timing=camera_timing,
                    )
                )

                enqueued = self._recorder.add_frame(state=state, action=action, images=images, extras=extras)
                self._last_loop_duration_ms = (time.monotonic() - loop_started_at) * 1000.0
                if enqueued is False:
                    self._skipped_frame_count += 1
                    continue
                self._frame_count += 1
                self._maybe_warn_low_fps()
            except Exception as exc:
                self._last_error = str(exc)
                logger.exception("Hardware dataset recording failed")
                self._active = False
                break

    def _wait_for_startup_data(self) -> None:
        deadline = time.monotonic() + _STARTUP_TIMEOUT_S
        last_missing = "startup data"

        while time.monotonic() < deadline:
            state = self._collect_signal_vector("state")
            action = self._collect_signal_vector("action")
            images, extras, _ = self._collect_camera_observations(timeout_ms=100)
            if state is not None and action is not None and images is not None and extras is not None:
                return

            missing: list[str] = []
            if state is None:
                missing.append("robot state")
            if action is None:
                missing.append("robot action")
            if images is None or extras is None:
                missing.append("camera/depth frames")
            last_missing = ", ".join(missing)
            self._startup_skip_count += 1
            time.sleep(0.02)

        raise RuntimeError(f"Timed out waiting for hardware dataset startup data: {last_missing}")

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

    def _collect_images(
        self, timeout_ms: float = 0
    ) -> tuple[dict[str, np.ndarray], _CameraTiming] | tuple[None, None]:
        if not self._camera_sources:
            return {}, _CameraTiming(age_ms={}, reused={}, stale={})

        target_h, target_w = self._camera_sources[0].image_size
        images: dict[str, np.ndarray] = {}
        timing = _CameraTiming(age_ms={}, reused={}, stale={})
        for source in self._camera_sources:
            frame_data = self._get_latest_frame_data(source, timeout_ms=timeout_ms)
            if frame_data is None:
                frame_data = self._cached_frame_data(source)
            if frame_data is None:
                return None, None
            image = self._normalize_rgb_image(np.asarray(frame_data.image), (target_h, target_w))
            if image is None:
                return None, None
            self._update_camera_timing(source.name, frame_data, timing)
            self._remember_camera_frame(source, image, frame_data)
            images[source.name] = self._last_camera_images[source.name]
        return images, timing

    def _collect_camera_observations(
        self,
        timeout_ms: float = 0,
    ) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], _CameraTiming] | tuple[None, None, None]:
        image_result = self._collect_images(timeout_ms=timeout_ms)
        images, timing = image_result
        if images is None or timing is None:
            return None, None, None

        target_h, target_w = self._camera_sources[0].image_size if self._camera_sources else (480, 640)
        extras: dict[str, np.ndarray] = {}
        for source in self._camera_sources:
            if not source.record_depth:
                continue

            frame_id = self._last_camera_frame_ids.get(source.name)
            if frame_id is None:
                return None, None, None
            depth_image = self._depth_from_latest_frame(source, frame_id)
            if depth_image is None:
                return None, None, None

            depth_key = _depth_feature_key(source)
            extras[depth_key] = np.ascontiguousarray(depth_image)
            if source.record_confidence:
                confidence_image = self._confidence_from_latest_frame(source, frame_id)
                if confidence_image is None:
                    return None, None, None
                extras[_confidence_feature_key(source)] = np.ascontiguousarray(confidence_image)
            if source.record_depth_video:
                depth_video_name = _depth_video_name(source)
                heatmap = self._normalize_rgb_image(depth_to_heatmap_rgb(depth_image), (target_h, target_w))
                if heatmap is None:
                    return None, None, None
                images[depth_video_name] = heatmap
                timing.age_ms[depth_video_name] = timing.age_ms.get(source.name, 0.0)
                timing.reused[depth_video_name] = timing.reused.get(source.name, 0)
                timing.stale[depth_video_name] = timing.stale.get(source.name, 0)
                self._camera_reused_counts.setdefault(depth_video_name, 0)
                self._camera_stale_counts.setdefault(depth_video_name, 0)
                self._camera_reused_counts[depth_video_name] += timing.reused[depth_video_name]
                self._camera_stale_counts[depth_video_name] += timing.stale[depth_video_name]
        return images, extras, timing

    def _get_latest_frame_data(
        self, source: HardwareCameraSource, timeout_ms: float
    ) -> _SnapshotFrameData | None:
        get_frame_data = getattr(source.camera, "get_frame_data", None)
        if callable(get_frame_data):
            frame_data = get_frame_data(timeout_ms=timeout_ms)
            if frame_data is None:
                return None
            return _SnapshotFrameData(
                image=np.asarray(frame_data.image),
                timestamp_ns=int(frame_data.timestamp_ns),
                frame_id=int(frame_data.frame_id),
                extras=_coerce_frame_extras(getattr(frame_data, "extras", None)),
            )

        frame = source.camera.async_read(timeout_ms=timeout_ms)
        if frame is None:
            return None
        return _SnapshotFrameData(
            image=np.asarray(frame),
            timestamp_ns=time.monotonic_ns(),
            frame_id=id(frame),
            extras=None,
        )

    def _cached_frame_data(self, source: HardwareCameraSource) -> _SnapshotFrameData | None:
        image = self._last_camera_images.get(source.name)
        frame_id = self._last_camera_frame_ids.get(source.name)
        timestamp_ns = self._last_camera_timestamps_ns.get(source.name)
        if image is None or frame_id is None or timestamp_ns is None:
            return None

        extras = None
        depth = self._last_camera_depths.get(_depth_feature_key(source))
        if depth is not None:
            extras = {"depth": depth}
        confidence = self._last_camera_confidences.get(_confidence_feature_key(source))
        if confidence is not None:
            extras = extras or {}
            extras["confidence"] = confidence
        return _SnapshotFrameData(
            image=image,
            timestamp_ns=timestamp_ns,
            frame_id=frame_id,
            extras=extras,
        )

    def _remember_camera_frame(
        self,
        source: HardwareCameraSource,
        image: np.ndarray,
        frame_data: _SnapshotFrameData,
    ) -> None:
        feature_name = source.name
        self._last_camera_images[feature_name] = np.ascontiguousarray(image)
        self._last_camera_frame_ids[feature_name] = frame_data.frame_id
        self._last_camera_timestamps_ns[feature_name] = frame_data.timestamp_ns
        if frame_data.extras is not None and "depth" in frame_data.extras:
            depth_key = _depth_feature_key(source)
            self._last_camera_depths[depth_key] = np.ascontiguousarray(frame_data.extras["depth"])
            self._last_camera_depth_frame_ids[depth_key] = frame_data.frame_id
        if frame_data.extras is not None and "confidence" in frame_data.extras:
            confidence_key = _confidence_feature_key(source)
            self._last_camera_confidences[confidence_key] = np.ascontiguousarray(
                frame_data.extras["confidence"]
            )
            self._last_camera_confidence_frame_ids[confidence_key] = frame_data.frame_id

    def _depth_from_latest_frame(self, source: HardwareCameraSource, frame_id: int) -> np.ndarray | None:
        depth_key = _depth_feature_key(source)
        depth = self._last_camera_depths.get(depth_key)
        if depth is None:
            return None
        if self._last_camera_depth_frame_ids.get(depth_key) != frame_id:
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
        self._last_camera_depths[depth_key] = np.ascontiguousarray(depth_image)
        return self._last_camera_depths[depth_key]

    def _confidence_from_latest_frame(self, source: HardwareCameraSource, frame_id: int) -> np.ndarray | None:
        confidence_key = _confidence_feature_key(source)
        confidence = self._last_camera_confidences.get(confidence_key)
        if confidence is None:
            return None
        if self._last_camera_confidence_frame_ids.get(confidence_key) != frame_id:
            return None

        confidence_image = np.asarray(confidence)
        if confidence_image.ndim != 2:
            raise RuntimeError(
                f"{source.label} confidence frame must be 2D, got shape {confidence_image.shape}"
            )
        if confidence_image.dtype != np.uint8:
            confidence_image = confidence_image.astype(np.uint8, copy=False)
        expected_size = source.depth_size or source.image_size
        if confidence_image.shape != expected_size:
            raise RuntimeError(
                f"{source.label} confidence frame shape {confidence_image.shape} does not match {expected_size}"
            )
        self._last_camera_confidences[confidence_key] = np.ascontiguousarray(confidence_image)
        return self._last_camera_confidences[confidence_key]

    def _normalize_rgb_image(self, image: np.ndarray, target_size: tuple[int, int]) -> np.ndarray | None:
        target_h, target_w = target_size
        if image.ndim != 3 or image.shape[2] != 3:
            return None
        if image.dtype != np.uint8:
            image = np.clip(image, 0, 255).astype(np.uint8)
        if image.shape[:2] != (target_h, target_w):
            import cv2

            image = cv2.resize(image, (target_w, target_h), interpolation=cv2.INTER_AREA)
        return np.ascontiguousarray(image)

    def _update_camera_timing(
        self,
        feature_name: str,
        frame_data: _SnapshotFrameData,
        timing: _CameraTiming,
    ) -> None:
        previous_frame_id = self._last_camera_frame_ids.get(feature_name)
        reused = int(previous_frame_id == frame_data.frame_id)
        age_ms = (time.monotonic_ns() - frame_data.timestamp_ns) / 1e6
        stale = int(age_ms > self._camera_stale_threshold_ms())
        timing.age_ms[feature_name] = float(age_ms)
        timing.reused[feature_name] = reused
        timing.stale[feature_name] = stale
        self._camera_reused_counts.setdefault(feature_name, 0)
        self._camera_stale_counts.setdefault(feature_name, 0)
        self._camera_reused_counts[feature_name] += reused
        self._camera_stale_counts[feature_name] += stale

    def _camera_feature_names(self) -> list[str]:
        camera_names: list[str] = []
        for source in self._camera_sources:
            camera_names.append(source.name)
            if source.record_depth and source.record_depth_video:
                camera_names.append(_depth_video_name(source))
        return camera_names

    def _build_dataset_metadata(self) -> dict[str, Any]:
        return {
            "beavr": {
                "hardware_cameras": {
                    "version": 1,
                    "cameras": [_camera_metadata_entry(source) for source in self._camera_sources],
                }
            }
        }

    def _build_extra_features(self) -> dict[str, dict[str, Any]]:
        features: dict[str, dict[str, Any]] = {}
        if self._robot_signals:
            signal_names = [signal.robot_id for signal in self._robot_signals]
            features[_motion_valid_feature_key()] = {
                "dtype": "uint8",
                "shape": (len(self._robot_signals),),
                "names": signal_names,
            }
            features[_xarm_error_feature_key()] = {
                "dtype": "int32",
                "shape": (len(self._robot_signals),),
                "names": signal_names,
            }
            features[_rebase_event_feature_key()] = {
                "dtype": "uint8",
                "shape": (len(self._robot_signals),),
                "names": signal_names,
            }
            features[_sample_time_feature_key()] = {
                "dtype": "float32",
                "shape": (1,),
                "names": ["sample_time_s"],
            }
            features[_loop_duration_feature_key()] = {
                "dtype": "float32",
                "shape": (1,),
                "names": ["loop_duration_ms"],
            }
            features[_timing_valid_feature_key()] = {
                "dtype": "uint8",
                "shape": (1,),
                "names": ["timing_valid"],
            }
            if self._camera_feature_names_cache:
                features[_camera_age_feature_key()] = {
                    "dtype": "float32",
                    "shape": (len(self._camera_feature_names_cache),),
                    "names": self._camera_feature_names_cache,
                }
                features[_camera_reused_feature_key()] = {
                    "dtype": "uint8",
                    "shape": (len(self._camera_feature_names_cache),),
                    "names": self._camera_feature_names_cache,
                }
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
            if source.record_confidence:
                features[_confidence_feature_key(source)] = {
                    "dtype": "uint8",
                    "shape": depth_size,
                    "names": ["height", "width"],
                }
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

    def _collect_motion_diagnostics(self) -> dict[str, np.ndarray]:
        statuses: list[RobotCommandStatus] = []
        for signal in self._robot_signals:
            payload = signal.diagnostics_subscriber.receive()
            try:
                status = RobotCommandStatus.from_payload(payload)
            except Exception as exc:
                logger.debug("Failed to parse hardware motion diagnostics: %s", exc)
                status = None
            if status is None:
                status = signal.last_diagnostics or RobotCommandStatus.healthy()
            signal.last_diagnostics = status
            statuses.append(status)

        return {
            _motion_valid_feature_key(): np.asarray(
                [1 if status.motion_valid else 0 for status in statuses],
                dtype=np.uint8,
            ),
            _xarm_error_feature_key(): np.asarray(
                [status.xarm_error_code for status in statuses],
                dtype=np.int32,
            ),
            _rebase_event_feature_key(): np.asarray(
                [1 if status.rebase_event else 0 for status in statuses],
                dtype=np.uint8,
            ),
        }

    def _collect_timing_diagnostics(
        self,
        *,
        sample_time_s: float,
        loop_duration_ms: float,
        schedule_lag_ms: float,
        camera_timing: _CameraTiming,
    ) -> dict[str, np.ndarray]:
        camera_age = np.asarray(
            [camera_timing.age_ms.get(name, 0.0) for name in self._camera_feature_names_cache],
            dtype=np.float32,
        )
        camera_reused = np.asarray(
            [camera_timing.reused.get(name, 0) for name in self._camera_feature_names_cache],
            dtype=np.uint8,
        )
        camera_stale = any(camera_timing.stale.get(name, 0) for name in self._camera_feature_names_cache)
        schedule_lagged = schedule_lag_ms > (1000.0 / self._fps)
        if schedule_lagged:
            self._schedule_lag_count += 1
        timing_valid = not schedule_lagged and not camera_stale
        if not timing_valid:
            self._timing_invalid_count += 1

        extras: dict[str, np.ndarray] = {
            _sample_time_feature_key(): np.asarray([sample_time_s], dtype=np.float32),
            _loop_duration_feature_key(): np.asarray([loop_duration_ms], dtype=np.float32),
            _timing_valid_feature_key(): np.asarray([1 if timing_valid else 0], dtype=np.uint8),
        }
        if self._camera_feature_names_cache:
            extras[_camera_age_feature_key()] = camera_age
            extras[_camera_reused_feature_key()] = camera_reused
        return extras

    def _camera_stale_threshold_ms(self) -> float:
        return max(_MIN_CAMERA_STALE_MS, (1000.0 / self._fps) * _CAMERA_STALE_FACTOR)

    def _maybe_warn_low_fps(self) -> None:
        if self._started_at is None:
            return
        now = time.monotonic()
        elapsed_s = now - self._started_at
        if elapsed_s < _FPS_WARNING_WINDOW_S or now - self._last_fps_warning_at < _FPS_WARNING_WINDOW_S:
            return
        measured_fps = self._frame_count / elapsed_s if elapsed_s > 0 else 0.0
        if measured_fps >= self._fps * _FPS_WARNING_FACTOR:
            return
        self._last_fps_warning_at = now
        logger.warning(
            "Hardware dataset recorder below target FPS: %.1f measured vs %d target "
            "(frames=%d timing_invalid=%d reused=%s stale=%s)",
            measured_fps,
            self._fps,
            self._frame_count,
            self._timing_invalid_count,
            self._camera_reused_counts,
            self._camera_stale_counts,
        )

    def _log_recording_summary(self, elapsed_s: float) -> None:
        if self._frame_count == 0 and elapsed_s <= 0:
            return
        measured_fps = self._frame_count / elapsed_s if elapsed_s > 0 else 0.0
        logger.info(
            "Hardware dataset recording summary | target_fps=%d measured_fps=%.2f "
            "frames=%d elapsed=%.2fs skipped=%d startup_skips=%d timing_invalid=%d "
            "schedule_lag=%d dropped=%d reused=%s stale=%s",
            self._fps,
            measured_fps,
            self._frame_count,
            elapsed_s,
            self._skipped_frame_count,
            self._startup_skip_count,
            self._timing_invalid_count,
            self._schedule_lag_count,
            self._dropped_frame_count,
            self._camera_reused_counts,
            self._camera_stale_counts,
        )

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
            for subscriber in (
                signal.state_subscriber,
                signal.action_subscriber,
                signal.diagnostics_subscriber,
            ):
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


def _camera_metadata_entry(source: HardwareCameraSource) -> dict[str, Any]:
    calibration = dict(source.calibration_metadata or {})
    entry: dict[str, Any] = {
        "feature_name": source.name,
        "label": source.label,
        "stream_id": source.stream_id,
        "camera_type": source.camera_type,
        "device": source.device,
        "image_size": {"height": int(source.image_size[0]), "width": int(source.image_size[1])},
        "fps": source.fps,
        "source": calibration.get("source", "calibration_required"),
        "intrinsics": calibration.get("intrinsics"),
        "depth": calibration.get("depth"),
    }
    for key in ("calibration_status", "selection", "aligned_depth_to_color", "approximate_intrinsics"):
        if key in calibration:
            entry[key] = calibration[key]
    return entry


def _depth_name(source: HardwareCameraSource) -> str:
    return source.depth_name or source.name


def _depth_feature_key(source: HardwareCameraSource) -> str:
    return f"observation.depths.{_depth_name(source)}"


def _confidence_feature_key(source: HardwareCameraSource) -> str:
    return f"observation.confidence.{_depth_name(source)}"


def _depth_video_name(source: HardwareCameraSource) -> str:
    return source.depth_video_name or f"{_depth_name(source)}.depth_heatmap"


def _motion_valid_feature_key() -> str:
    return "observation.teleop.motion_valid"


def _xarm_error_feature_key() -> str:
    return "observation.teleop.xarm_error_code"


def _rebase_event_feature_key() -> str:
    return "observation.teleop.rebase_event"


def _sample_time_feature_key() -> str:
    return "observation.teleop.sample_time_s"


def _loop_duration_feature_key() -> str:
    return "observation.teleop.loop_duration_ms"


def _camera_age_feature_key() -> str:
    return "observation.teleop.camera_age_ms"


def _camera_reused_feature_key() -> str:
    return "observation.teleop.camera_reused"


def _timing_valid_feature_key() -> str:
    return "observation.teleop.timing_valid"


def _coerce_frame_extras(extras: Any) -> dict[str, np.ndarray] | None:
    if not isinstance(extras, dict):
        return None
    coerced: dict[str, np.ndarray] = {}
    for key, value in extras.items():
        if value is None:
            continue
        coerced[str(key)] = np.asarray(value)
    return coerced or None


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
