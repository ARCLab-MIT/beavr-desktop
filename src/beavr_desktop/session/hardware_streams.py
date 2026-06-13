from __future__ import annotations

import logging
import re
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

from .cameras import (
    CAMERA_TYPE_OPENCV,
    CAMERA_TYPE_REALSENSE,
    MODALITY_DEPTH,
    MODALITY_RGB,
    create_camera_adapter,
    normalize_camera_type,
)

logger = logging.getLogger(__name__)

DEFAULT_HARDWARE_STREAM_PORT = 8080
DEFAULT_HARDWARE_STREAM_BITRATE = 8_000_000
DEFAULT_HARDWARE_STREAM_RESOLUTION = (640, 480)
DEFAULT_HARDWARE_STREAM_FPS = 30

LiveKitEnsureFn = Callable[[str | None], tuple[bool, str]]


def make_stream_id(label: str, device: int | str) -> str:
    """Create a stable stream id from user-visible camera facts."""
    raw = f"{label}-{device}"
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return slug or "hardware-camera"


def _normalize_modalities(
    value: Any,
    *,
    camera_type: str,
    record_depth: bool,
) -> tuple[str, ...]:
    if value is None:
        return (MODALITY_RGB, MODALITY_DEPTH) if record_depth else (MODALITY_RGB,)

    if isinstance(value, str):
        raw_modalities = re.split(r"[, ]+", value)
    else:
        raw_modalities = value
    modalities = tuple(str(modality).strip().lower() for modality in raw_modalities if str(modality).strip())
    if MODALITY_RGB not in modalities:
        modalities = (MODALITY_RGB, *modalities)
    if record_depth and camera_type == CAMERA_TYPE_REALSENSE and MODALITY_DEPTH not in modalities:
        modalities = (*modalities, MODALITY_DEPTH)
    if not record_depth:
        modalities = tuple(modality for modality in modalities if modality != MODALITY_DEPTH)
    return modalities or (MODALITY_RGB,)


@dataclass(frozen=True)
class HardwareCameraStreamSpec:
    """Runtime-neutral description of one hardware camera stream."""

    stream_id: str
    label: str
    device: int | str
    enabled: bool = True
    resolution: tuple[int, int] = DEFAULT_HARDWARE_STREAM_RESOLUTION
    fps: int = DEFAULT_HARDWARE_STREAM_FPS
    bitrate: int = DEFAULT_HARDWARE_STREAM_BITRATE
    http_port: int = DEFAULT_HARDWARE_STREAM_PORT
    room_name: str | None = None
    identity: str | None = None
    camera_type: str = CAMERA_TYPE_OPENCV
    modalities: tuple[str, ...] = (MODALITY_RGB,)
    record_depth: bool = False
    camera_profile: str | None = None
    align_depth_to_color: bool = False
    advanced_config_path: str | None = None
    enable_confidence: bool = True

    @property
    def resolved_room_name(self) -> str:
        return self.room_name or self.stream_id

    @property
    def resolved_identity(self) -> str:
        return self.identity or self.stream_id

    @classmethod
    def from_camera_info(
        cls,
        camera: dict[str, Any],
        *,
        index: int,
        resolution: tuple[int, int] = DEFAULT_HARDWARE_STREAM_RESOLUTION,
        fps: int = DEFAULT_HARDWARE_STREAM_FPS,
        bitrate: int = DEFAULT_HARDWARE_STREAM_BITRATE,
        enabled: bool = True,
    ) -> HardwareCameraStreamSpec:
        if "id" not in camera or camera["id"] in (None, ""):
            raise ValueError(f"Camera entry at index {index} is missing an explicit device id")

        device = camera["id"]
        label = str(camera.get("name") or device)
        stream_id = make_stream_id(label, device)
        camera_type = normalize_camera_type(camera.get("camera_type") or camera.get("type"))
        record_depth = bool(camera.get("record_depth", camera_type == CAMERA_TYPE_REALSENSE))
        stream_resolution = camera.get("stream_resolution")
        if stream_resolution:
            resolution = (int(stream_resolution[0]), int(stream_resolution[1]))
        if camera.get("stream_fps"):
            fps = int(camera["stream_fps"])
        modalities = _normalize_modalities(
            camera.get("modalities"),
            camera_type=camera_type,
            record_depth=record_depth,
        )
        return cls(
            stream_id=stream_id,
            label=label,
            device=device,
            enabled=enabled,
            resolution=resolution,
            fps=fps,
            bitrate=bitrate,
            http_port=DEFAULT_HARDWARE_STREAM_PORT + index,
            camera_type=camera_type,
            modalities=modalities,
            record_depth=record_depth,
            camera_profile=camera.get("camera_profile"),
            align_depth_to_color=bool(camera.get("align_depth_to_color", False)),
            advanced_config_path=camera.get("advanced_config_path"),
            enable_confidence=bool(camera.get("enable_confidence", True)),
        )

    @classmethod
    def manual(
        cls,
        device: int | str,
        *,
        resolution: tuple[int, int] = DEFAULT_HARDWARE_STREAM_RESOLUTION,
        fps: int = DEFAULT_HARDWARE_STREAM_FPS,
        bitrate: int = DEFAULT_HARDWARE_STREAM_BITRATE,
        http_port: int = DEFAULT_HARDWARE_STREAM_PORT,
        room_name: str | None = None,
        identity: str | None = None,
        camera_type: str = CAMERA_TYPE_OPENCV,
        modalities: tuple[str, ...] | str | None = None,
        record_depth: bool | None = None,
        align_depth_to_color: bool = False,
        advanced_config_path: str | None = None,
        enable_confidence: bool = True,
    ) -> HardwareCameraStreamSpec:
        label = f"Manual Camera {device}"
        stream_id = make_stream_id(label, device)
        camera_type = normalize_camera_type(camera_type)
        resolved_record_depth = (
            bool(record_depth) if record_depth is not None else camera_type == CAMERA_TYPE_REALSENSE
        )
        resolved_modalities = _normalize_modalities(
            modalities,
            camera_type=camera_type,
            record_depth=resolved_record_depth,
        )
        return cls(
            stream_id=stream_id,
            label=label,
            device=device,
            resolution=resolution,
            fps=fps,
            bitrate=bitrate,
            http_port=http_port,
            room_name=room_name,
            identity=identity,
            camera_type=camera_type,
            modalities=resolved_modalities,
            record_depth=resolved_record_depth,
            align_depth_to_color=align_depth_to_color,
            advanced_config_path=advanced_config_path,
            enable_confidence=enable_confidence,
        )


@dataclass(frozen=True)
class HardwareCameraStreamStatus:
    """User-facing status for one hardware stream."""

    stream_id: str
    label: str
    device: int | str
    http_port: int
    room_name: str
    running: bool
    frame_count: int = 0
    fps: float = 0.0
    drop_count: int = 0
    last_error: str | None = None
    camera_type: str = CAMERA_TYPE_OPENCV
    modalities: tuple[str, ...] = (MODALITY_RGB,)
    record_depth: bool = False
    camera_profile: str | None = None


@dataclass
class _HardwareCameraRuntime:
    spec: HardwareCameraStreamSpec
    camera: Any
    server: Any
    thread: threading.Thread
    group_stream_ids: tuple[str, ...] = ()
    group_cameras: tuple[Any, ...] = ()


class HardwareCameraStreamManager:
    """Owns hardware camera stream lifecycles without mixing them into teleop."""

    def __init__(self, ensure_livekit_server: LiveKitEnsureFn):
        self._ensure_livekit_server = ensure_livekit_server
        self._streams: dict[str, _HardwareCameraRuntime] = {}
        self._known_specs: dict[str, HardwareCameraStreamSpec] = {}
        self._last_errors: dict[str, str] = {}

    def is_running(self, stream_id: str | None = None) -> bool:
        if stream_id is not None:
            runtime = self._streams.get(stream_id)
            return bool(runtime and runtime.thread.is_alive())
        return any(runtime.thread.is_alive() for runtime in self._streams.values())

    def active_cameras(self) -> list[tuple[HardwareCameraStreamSpec, Any]]:
        """Return active cameras in user-selected stream order."""
        cameras: list[tuple[HardwareCameraStreamSpec, Any]] = []
        for stream_id in self._known_specs:
            runtime = self._streams.get(stream_id)
            if runtime is not None and runtime.thread.is_alive():
                cameras.append((runtime.spec, runtime.camera))
        return cameras

    def start_streams(
        self,
        specs: list[HardwareCameraStreamSpec],
        *,
        livekit_node_ip: str | None = None,
    ) -> tuple[bool, str]:
        enabled_specs = [spec for spec in specs if spec.enabled]
        if not enabled_specs:
            return False, "No hardware camera streams selected"
        duplicate_message = _duplicate_device_message(enabled_specs)
        if duplicate_message:
            for spec in enabled_specs:
                self._known_specs[spec.stream_id] = spec
                self._last_errors[spec.stream_id] = duplicate_message
            return False, duplicate_message

        selected_ids = {spec.stream_id for spec in enabled_specs}
        for stream_id in list(self._streams):
            if stream_id not in selected_ids:
                self.stop_stream(stream_id)
        for stream_id in list(self._known_specs):
            if stream_id not in selected_ids:
                self._known_specs.pop(stream_id, None)
                self._last_errors.pop(stream_id, None)

        if len(enabled_specs) > 1:
            return self._start_multi_streams(enabled_specs, livekit_node_ip=livekit_node_ip)

        messages: list[str] = []
        failures: list[str] = []
        running_count = 0
        for spec in enabled_specs:
            success, message = self.start_stream(spec, livekit_node_ip=livekit_node_ip)
            messages.append(message)
            if not success:
                failures.append(f"{spec.label}: {message}")
            elif self.is_running(spec.stream_id):
                running_count += 1

        if failures:
            return (
                False,
                f"Started {running_count}/{len(enabled_specs)} hardware camera streams; "
                f"failed {len(failures)}: {'; '.join(failures)}",
            )
        return True, "; ".join(messages)

    def start_stream(
        self,
        spec: HardwareCameraStreamSpec,
        *,
        livekit_node_ip: str | None = None,
    ) -> tuple[bool, str]:
        if not spec.enabled:
            return True, f"{spec.label} disabled"

        self._known_specs[spec.stream_id] = spec
        existing = self._streams.get(spec.stream_id)
        if existing and existing.thread.is_alive():
            if existing.spec == spec:
                return True, f"{spec.label} already streaming on port {existing.spec.http_port}"
            self._streams.pop(spec.stream_id, None)
            self._stop_runtime(existing)
        elif existing:
            self._streams.pop(spec.stream_id, None)
            self._stop_runtime(existing)

        if self._port_in_use_by_other_stream(spec):
            message = f"Port {spec.http_port} is already assigned to another camera stream"
            self._last_errors[spec.stream_id] = message
            return False, message

        if not _is_port_available(spec.http_port):
            message = f"Port {spec.http_port} is already in use"
            self._last_errors[spec.stream_id] = message
            return False, message

        success, message = self._ensure_livekit_server(livekit_node_ip)
        if not success:
            self._last_errors[spec.stream_id] = message
            return False, f"LiveKit setup failed: {message}"

        runtime: _HardwareCameraRuntime | None = None
        try:
            runtime = self._create_runtime(spec, livekit_node_ip)
            runtime.thread.start()
            if not _wait_for_http_ready(spec.http_port):
                self._stop_runtime(runtime)
                message = f"{spec.label} stream did not become ready on port {spec.http_port}"
                self._last_errors[spec.stream_id] = message
                return False, message
            if not runtime.thread.is_alive():
                self._stop_runtime(runtime)
                message = f"{spec.label} stream exited during startup"
                self._last_errors[spec.stream_id] = message
                return False, message
            if not _wait_for_first_frame(runtime.camera):
                detail = _camera_startup_diagnostic(runtime.camera)
                self._stop_runtime(runtime)
                message = f"{spec.label} opened but did not publish frames: {detail}"
                self._last_errors[spec.stream_id] = message
                return False, message

            self._streams[spec.stream_id] = runtime
            self._last_errors.pop(spec.stream_id, None)
            logger.info(
                "Hardware camera stream started: id=%s label=%s device=%s room=%s port=%s",
                spec.stream_id,
                spec.label,
                spec.device,
                spec.resolved_room_name,
                spec.http_port,
            )
            return True, f"{spec.label} streaming on port {spec.http_port}"
        except Exception as exc:
            message = str(exc)
            self._last_errors[spec.stream_id] = message
            logger.exception("Failed to start hardware camera stream %s", spec.stream_id)
            if runtime is not None:
                self._stop_runtime(runtime)
            return False, message

    def stop_stream(self, stream_id: str) -> None:
        runtime = self._streams.pop(stream_id, None)
        if runtime is not None:
            for grouped_stream_id in runtime.group_stream_ids or (stream_id,):
                if grouped_stream_id != stream_id:
                    self._streams.pop(grouped_stream_id, None)
                self._known_specs.pop(grouped_stream_id, None)
                self._last_errors.pop(grouped_stream_id, None)
            self._stop_runtime(runtime)
        else:
            self._known_specs.pop(stream_id, None)
            self._last_errors.pop(stream_id, None)

    def stop_all(self) -> None:
        stopped_servers: set[int] = set()
        for stream_id in list(self._streams):
            runtime = self._streams.pop(stream_id, None)
            if runtime is not None and id(runtime.server) not in stopped_servers:
                stopped_servers.add(id(runtime.server))
                self._stop_runtime(runtime)
        self._known_specs.clear()
        self._last_errors.clear()

    def statuses(self) -> list[HardwareCameraStreamStatus]:
        statuses: list[HardwareCameraStreamStatus] = []
        for stream_id, spec in self._known_specs.items():
            runtime = self._streams.get(stream_id)
            if runtime is not None:
                spec = runtime.spec
                stats = getattr(runtime.camera, "stats", None)
                statuses.append(
                    HardwareCameraStreamStatus(
                        stream_id=stream_id,
                        label=spec.label,
                        device=spec.device,
                        http_port=spec.http_port,
                        room_name=spec.resolved_room_name,
                        running=runtime.thread.is_alive(),
                        frame_count=getattr(stats, "frame_count", 0),
                        fps=getattr(stats, "fps", 0.0),
                        drop_count=getattr(stats, "drop_count", 0),
                        last_error=self._last_errors.get(stream_id),
                        camera_type=spec.camera_type,
                        modalities=spec.modalities,
                        record_depth=spec.record_depth,
                        camera_profile=spec.camera_profile,
                    )
                )
                continue

            statuses.append(
                HardwareCameraStreamStatus(
                    stream_id=stream_id,
                    label=spec.label,
                    device=spec.device,
                    http_port=spec.http_port,
                    room_name=spec.resolved_room_name,
                    running=False,
                    last_error=self._last_errors.get(stream_id),
                    camera_type=spec.camera_type,
                    modalities=spec.modalities,
                    record_depth=spec.record_depth,
                    camera_profile=spec.camera_profile,
                )
            )
        return statuses

    def _create_runtime(
        self,
        spec: HardwareCameraStreamSpec,
        livekit_node_ip: str | None,
    ) -> _HardwareCameraRuntime:
        import importlib.resources

        from beavr_network.video.livekit import (
            LiveKitCameraStream,
            LiveKitConfig,
            create_livekit_server_runtime,
        )

        camera = create_camera_adapter(
            camera_type=spec.camera_type,
            device=spec.device,
            resolution=spec.resolution,
            fps=spec.fps,
            record_depth=spec.record_depth,
            align_depth_to_color=spec.align_depth_to_color,
            advanced_config_path=spec.advanced_config_path,
            enable_confidence=spec.enable_confidence,
        )
        camera.connect()
        stream_width = int(getattr(camera, "width", spec.resolution[0]) or spec.resolution[0])
        stream_height = int(getattr(camera, "height", spec.resolution[1]) or spec.resolution[1])

        try:
            web_client_dir = importlib.resources.files("beavr_network.video.livekit.clients") / "web"
            livekit_config = LiveKitConfig(
                livekit_url="ws://localhost:7880",
                external_livekit_url=f"ws://{livekit_node_ip}:7880" if livekit_node_ip else None,
                room_name=spec.resolved_room_name,
                identity=spec.resolved_identity,
                width=stream_width,
                height=stream_height,
                fps=spec.fps,
                bitrate=spec.bitrate,
                http_port=spec.http_port,
                host="0.0.0.0",
                doc_root=str(web_client_dir),
            )
            livekit_runtime = create_livekit_server_runtime(
                [LiveKitCameraStream(camera, livekit_config)],
                single_thread_name=f"HardwareCameraStream-{spec.stream_id}",
            )
            return _HardwareCameraRuntime(
                spec=spec,
                camera=camera,
                server=livekit_runtime.server,
                thread=livekit_runtime.thread,
            )
        except Exception:
            camera.disconnect()
            raise

    def _start_multi_streams(
        self,
        specs: list[HardwareCameraStreamSpec],
        *,
        livekit_node_ip: str | None,
    ) -> tuple[bool, str]:
        for spec in specs:
            self._known_specs[spec.stream_id] = spec

        all_already_running = all(
            spec.stream_id in self._streams
            and self._streams[spec.stream_id].thread.is_alive()
            and self._streams[spec.stream_id].spec == spec
            for spec in specs
        )
        if all_already_running:
            return True, "; ".join(
                f"{spec.label} already streaming on port {spec.http_port}" for spec in specs
            )

        stopped_servers: set[int] = set()
        for spec in specs:
            existing = self._streams.pop(spec.stream_id, None)
            if existing is not None and id(existing.server) not in stopped_servers:
                stopped_servers.add(id(existing.server))
                self._stop_runtime(existing)

        for spec in specs:
            if self._port_in_use_by_other_stream(spec):
                message = f"Port {spec.http_port} is already assigned to another camera stream"
                self._last_errors[spec.stream_id] = message
                return False, message
        ports = [spec.http_port for spec in specs]
        if len(set(ports)) != len(ports):
            message = f"Hardware camera stream ports must be unique: {ports}"
            for spec in specs:
                self._last_errors[spec.stream_id] = message
            return False, message

        for spec in specs:
            if not _is_port_available(spec.http_port):
                message = f"Port {spec.http_port} is already in use"
                self._last_errors[spec.stream_id] = message
                return False, message

        success, message = self._ensure_livekit_server(livekit_node_ip)
        if not success:
            for spec in specs:
                self._last_errors[spec.stream_id] = message
            return False, f"LiveKit setup failed: {message}"

        runtime: _HardwareCameraRuntime | None = None
        try:
            runtime = self._create_multi_runtime(specs, livekit_node_ip)
            runtime.thread.start()

            for spec in specs:
                if not _wait_for_http_ready(spec.http_port):
                    self._stop_runtime(runtime)
                    for stream_id in runtime.group_stream_ids:
                        self._streams.pop(stream_id, None)
                    message = f"{spec.label} stream did not become ready on port {spec.http_port}"
                    self._last_errors[spec.stream_id] = message
                    return False, message

            if not runtime.thread.is_alive():
                self._stop_runtime(runtime)
                for stream_id in runtime.group_stream_ids:
                    self._streams.pop(stream_id, None)
                message = "Hardware camera stream exited during startup"
                for spec in specs:
                    self._last_errors[spec.stream_id] = message
                return False, message

            for stream_id in runtime.group_stream_ids:
                stream_runtime = self._streams.get(stream_id)
                camera = stream_runtime.camera if stream_runtime is not None else None
                if not _wait_for_first_frame(camera):
                    detail = _camera_startup_diagnostic(camera)
                    self._stop_runtime(runtime)
                    for grouped_stream_id in runtime.group_stream_ids:
                        self._streams.pop(grouped_stream_id, None)
                    spec = self._known_specs[stream_id]
                    message = f"{spec.label} opened but did not publish frames: {detail}"
                    self._last_errors[stream_id] = message
                    return False, message

            for stream_id in runtime.group_stream_ids:
                self._last_errors.pop(stream_id, None)

            logger.info(
                "Hardware camera multi-stream started: ids=%s ports=%s",
                ",".join(runtime.group_stream_ids),
                ",".join(
                    str(self._streams[stream_id].spec.http_port) for stream_id in runtime.group_stream_ids
                ),
            )
            return True, "; ".join(f"{spec.label} streaming on port {spec.http_port}" for spec in specs)
        except Exception as exc:
            message = str(exc)
            for spec in specs:
                self._last_errors[spec.stream_id] = message
            logger.exception("Failed to start hardware camera multi-stream")
            if runtime is not None:
                self._stop_runtime(runtime)
                for stream_id in runtime.group_stream_ids:
                    self._streams.pop(stream_id, None)
            return False, message

    def _create_multi_runtime(
        self,
        specs: list[HardwareCameraStreamSpec],
        livekit_node_ip: str | None,
    ) -> _HardwareCameraRuntime:
        import importlib.resources

        from beavr_network.video.livekit import (
            LiveKitCameraStream,
            LiveKitConfig,
            create_livekit_server_runtime,
        )

        cameras: list[Any] = []
        streams: list[LiveKitCameraStream] = []
        web_client_dir = importlib.resources.files("beavr_network.video.livekit.clients") / "web"
        group_stream_ids = tuple(spec.stream_id for spec in specs)
        room_name = f"hardware-{specs[0].http_port}-multi"

        try:
            for index, spec in enumerate(specs):
                camera = create_camera_adapter(
                    camera_type=spec.camera_type,
                    device=spec.device,
                    resolution=spec.resolution,
                    fps=spec.fps,
                    record_depth=spec.record_depth,
                    align_depth_to_color=spec.align_depth_to_color,
                    advanced_config_path=spec.advanced_config_path,
                    enable_confidence=spec.enable_confidence,
                )
                camera.connect()
                cameras.append(camera)
                stream_width = int(getattr(camera, "width", spec.resolution[0]) or spec.resolution[0])
                stream_height = int(getattr(camera, "height", spec.resolution[1]) or spec.resolution[1])
                livekit_config = LiveKitConfig(
                    livekit_url="ws://localhost:7880",
                    external_livekit_url=f"ws://{livekit_node_ip}:7880" if livekit_node_ip else None,
                    room_name=room_name,
                    identity="hardware-camera-publisher",
                    width=stream_width,
                    height=stream_height,
                    fps=spec.fps,
                    bitrate=spec.bitrate,
                    http_port=spec.http_port,
                    host="0.0.0.0",
                    doc_root=str(web_client_dir),
                    track_name=_make_track_name(spec.label, spec.device, index),
                )
                streams.append(LiveKitCameraStream(camera, livekit_config))
        except Exception:
            for camera in cameras:
                try:
                    camera.disconnect()
                except Exception:
                    pass
            raise

        livekit_runtime = create_livekit_server_runtime(
            streams,
            multi_thread_name="HardwareCameraMultiStream",
        )

        primary = _HardwareCameraRuntime(
            spec=specs[0],
            camera=cameras[0],
            server=livekit_runtime.server,
            thread=livekit_runtime.thread,
            group_stream_ids=group_stream_ids,
            group_cameras=tuple(cameras),
        )
        self._streams[specs[0].stream_id] = primary
        for spec, camera in zip(specs[1:], cameras[1:], strict=True):
            self._streams[spec.stream_id] = _HardwareCameraRuntime(
                spec=spec,
                camera=camera,
                server=livekit_runtime.server,
                thread=livekit_runtime.thread,
                group_stream_ids=group_stream_ids,
                group_cameras=tuple(cameras),
            )
        return primary

    def _stop_runtime(self, runtime: _HardwareCameraRuntime) -> None:
        try:
            runtime.server.request_shutdown()
            if runtime.thread.is_alive():
                runtime.thread.join(timeout=3.0)
                if runtime.thread.is_alive():
                    logger.warning("Hardware stream thread did not stop cleanly: %s", runtime.spec.stream_id)
        except Exception as exc:
            logger.warning("Error stopping hardware stream server %s: %s", runtime.spec.stream_id, exc)

        disconnected_cameras: set[int] = set()
        cameras = runtime.group_cameras or (runtime.camera,)
        for camera in cameras:
            if id(camera) in disconnected_cameras:
                continue
            disconnected_cameras.add(id(camera))
            try:
                camera.disconnect()
            except Exception as exc:
                logger.warning("Error disconnecting hardware camera %s: %s", runtime.spec.stream_id, exc)

    def _port_in_use_by_other_stream(self, spec: HardwareCameraStreamSpec) -> bool:
        for stream_id, runtime in self._streams.items():
            if stream_id != spec.stream_id and runtime.spec.http_port == spec.http_port:
                return True
        return False


def _make_track_name(label: str | None, device: int | str, index: int) -> str:
    raw = f"{label or 'camera'}-{device}-{index}"
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return f"camera-{slug or index}"


def _duplicate_device_message(specs: list[HardwareCameraStreamSpec]) -> str | None:
    seen: dict[tuple[str, str], str] = {}
    duplicates: list[str] = []
    for spec in specs:
        key = (normalize_camera_type(spec.camera_type), str(spec.device))
        previous = seen.get(key)
        if previous is not None:
            duplicates.append(f"{spec.label} duplicates {previous} on device {spec.device}")
        else:
            seen[key] = spec.label
    if not duplicates:
        return None
    return "Duplicate hardware camera selection: " + "; ".join(duplicates)


def _is_port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def _wait_for_http_ready(port: int, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urlopen(f"http://127.0.0.1:{port}/info", timeout=0.25) as response:
                return response.status == 200
        except (OSError, URLError):
            time.sleep(0.05)
    return False


def _wait_for_first_frame(camera: Any, timeout_s: float = 5.0) -> bool:
    stats = getattr(camera, "stats", None)
    if stats is None:
        return True

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if getattr(stats, "frame_count", 0) > 0:
            return True
        time.sleep(0.05)
    return False


def _camera_startup_diagnostic(camera: Any) -> str:
    if camera is None:
        return "camera runtime was not created"

    stats = getattr(camera, "stats", None)
    if stats is not None:
        frame_count = getattr(stats, "frame_count", 0)
        drop_count = getattr(stats, "drop_count", 0)
        fps = getattr(stats, "fps", 0.0)
        if drop_count:
            return f"camera produced 0 publishable frames, {drop_count} capture drops, {fps:.1f} fps"
        if frame_count == 0:
            return "camera capture thread produced no frames within startup timeout"

    try:
        frame = camera.async_read(timeout_ms=250)
    except Exception as exc:
        return f"camera read failed: {exc}"
    if frame is None:
        return "camera read timed out"
    shape = getattr(frame, "shape", None)
    dtype = getattr(frame, "dtype", None)
    return f"camera returned a frame after startup check (shape={shape}, dtype={dtype}); publisher did not observe it"
