import json
import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import zmq
from beavr_configs.core.enums import Command, ComponentType, HandSide
from beavr_configs.desktop.defaults import DEFAULT_DESKTOP_HOST
from beavr_configs.desktop.schemas import SessionConfig
from beavr_configs.network.discovery import SimDiscovery
from beavr_configs.sim.protocol import DiscoveryCommand, SceneId, SimSettingsCommand
from beavr_configs.sim.schemas import SimResponse, SimServerConfig
from beavr_configs.teleop import HandshakeCommand, TeleopPorts
from beavr_configs.teleop.schemas import PortName, TeleopClientConfig
from beavr_configs.teleop.vr import start_vr_monitor, stop_vr_monitor
from beavr_network.network.utils import fetch_discovery_info, wait_for_server_ready

from .cameras import CAMERA_TYPE_REALSENSE
from .datasets import (
    DatasetActionPlayer,
    HardwareCameraSource,
    HardwareDatasetRecorder,
    make_camera_feature_name,
)
from .hardware_streams import (
    HardwareCameraStreamManager,
    HardwareCameraStreamSpec,
    HardwareCameraStreamStatus,
)
from .manager import ProcessManager

logger = logging.getLogger(__name__)


def _depth_metadata_for_spec(spec: HardwareCameraStreamSpec) -> dict[str, str]:
    source = "realsense_sdk" if spec.camera_type == CAMERA_TYPE_REALSENSE else spec.camera_type
    metadata = {
        "camera.type": spec.camera_type,
        "depth.source": source,
        "depth.format": "z16",
        "depth.aligned_to_color": str(bool(spec.align_depth_to_color)).lower(),
        "confidence.source": "sdk_or_depth_validity",
    }
    if spec.camera_profile:
        metadata["camera.profile"] = spec.camera_profile
    if spec.advanced_config_path:
        metadata["realsense.advanced_config_path"] = spec.advanced_config_path
    return metadata


def _safe_output_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "_", value.lower()).strip("_")
    return slug or "camera"


class SessionState(Enum):
    """State of a teleop session."""

    IDLE = "idle"
    STARTING_SIM = "starting_sim"
    WAITING_FOR_SIM = "waiting_for_sim"
    STARTING_TELEOP = "starting_teleop"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


@dataclass
class SessionInfo:
    """Information about the current session."""

    robots: list[str] = field(default_factory=list)
    scene: SceneId | None = None
    laterality: HandSide = HandSide.right
    sim_host: str = ""
    discovery_port: int = 0
    observation_port: int = 0
    action_port: int = 0
    streaming_enabled: bool = False
    stream_port: int = 8080
    stream_host: str | None = None
    stream_cameras: list[str] = field(default_factory=list)
    stream_ports: list[int] = field(default_factory=list)

    @property
    def laterality_str(self) -> str:
        """Get string representation of laterality."""
        return self.laterality.name

    @classmethod
    def from_config(cls, config: SessionConfig) -> "SessionInfo":
        """Create SessionInfo from a SessionConfig."""
        stream_cameras = list(config.sim.stream_cameras or [])
        if not stream_cameras and config.sim.stream_camera:
            stream_cameras = [config.sim.stream_camera]

        return cls(
            robots=config.robot_names,
            scene=config.scene,
            laterality=config.laterality,
            sim_host=config.sim.host,
            discovery_port=config.sim.discovery_port,
            observation_port=config.sim.observation_port,
            action_port=config.sim.action_port,
            streaming_enabled=config.sim.enable_streaming,
            stream_port=config.sim.stream_port,
            stream_host=config.sim.livekit_node_ip,
            stream_cameras=stream_cameras,
            stream_ports=list(config.sim.stream_ports or []),
        )


@dataclass
class SessionStatus:
    """Current status of the session."""

    state: SessionState
    sim_running: bool = False
    teleop_running: bool = False
    message: str = ""
    error: str | None = None
    info: SessionInfo | None = None


@dataclass
class _HardwareVideoRecorder:
    """One ffmpeg recorder consuming one active hardware camera buffer."""

    stream_id: str
    label: str
    camera: Any
    output_path: str
    proc: Any
    thread: Any | None = None
    frame_count: int = 0
    started_at: float = 0.0


class SimSettingsClient:
    """Client for communicating with SimSettingsServer."""

    def __init__(self, host: str, port: int, context: zmq.Context | None = None):
        self._host = host
        self._port = port
        self._context = context or zmq.Context.instance()
        self._socket: zmq.Socket | None = None

    def _get_socket(self) -> zmq.Socket:
        if self._socket is None:
            self._socket = self._context.socket(zmq.REQ)
            self._socket.setsockopt(
                zmq.RCVTIMEO, 300000
            )  # 300s (5 min) timeout for long ops (push, finalize)
            self._socket.setsockopt(zmq.SNDTIMEO, 300000)
            self._socket.connect(f"tcp://{self._host}:{self._port}")
        return self._socket

    def send_command(self, cmd: SimSettingsCommand, payload: dict | None = None) -> SimResponse:
        """Send a command to the sim server."""
        try:
            socket = self._get_socket()
            msg = cmd.value
            if payload:
                msg += f" {json.dumps(payload)}"
            socket.send_string(msg)
            response = socket.recv_string()
            return SimResponse.from_dict(json.loads(response))
        except Exception as e:
            logger.error(f"Error sending command {cmd}: {e}")
            self._socket = None  # Force reconnect on next try
            return SimResponse(success=False, error=str(e))

    def close(self):
        if self._socket:
            self._socket.close()
            self._socket = None


class SessionOrchestrator:
    """Orchestrates a complete teleop session lifecycle.

    Handles the startup sequence:
    1. Start sim server with selected scene/robots
    2. Wait for sim server to be ready (discovery responding)
    3. Start teleop client connecting to sim server
    4. Monitor health of both processes

    And shutdown sequence:
    1. Stop teleop client
    2. Stop sim server
    """

    # Timing constants
    SIM_STARTUP_TIMEOUT_SEC = 30.0
    SIM_READY_CHECK_INTERVAL_SEC = 0.5

    def __init__(self, process_manager: ProcessManager):
        """Initialize the orchestrator.

        Args:
            process_manager: The process manager for launching/stopping processes
        """
        self._pm = process_manager
        self._state = SessionState.IDLE
        self._current_config: SessionConfig | None = None
        self._current_info: SessionInfo | None = None
        self._error_message: str | None = None
        self._settings_client: SimSettingsClient | None = None

        self._hw_streams = HardwareCameraStreamManager(self.ensure_livekit_server)

        # Hardware video recording
        self._hw_video_recording_active = False
        self._hw_recorded_frame_count = 0
        self._hw_video_recording_started_at: float | None = None
        self._hw_video_recorders: dict[str, _HardwareVideoRecorder] = {}

        # Hardware LeRobot dataset recording
        self._hw_dataset_recorder: HardwareDatasetRecorder | None = None
        self._hw_dataset_output_path: str | None = None
        self._dataset_player: DatasetActionPlayer | None = None

    def ensure_livekit_server(self, node_ip: str | None = None) -> tuple[bool, str]:
        """Ensure the LiveKit Docker container is running with the correct IP.

        This method:
        1. Checks if the container is running
        2. If running, verifies the configured IP matches the current local IP
        3. Restarts the container if IP has changed
        4. Starts a new container if not running

        Args:
            node_ip: IP to advertise to clients. If None, auto-detects the local IP.
                     Pass the Tailscale IP here when running in remote/WiFi mode.

        Returns:
            Tuple of (success, message)
        """
        import os
        import subprocess

        from beavr_configs.network import get_local_ipv4

        try:
            # Get current local IP (use override if provided, e.g. Tailscale IP)
            local_ip = node_ip or get_local_ipv4()

            # Get compose file path
            compose_path = self._get_livekit_compose_path()
            if not compose_path:
                return False, "Could not find LiveKit compose file"

            # 1. Check if container is already running
            # Note: docker-compose names containers as "{project}-{service}-{n}" e.g. "docker-livekit-1"
            check_cmd = ["docker", "ps", "--filter", "name=livekit", "--format", "{{.Names}}"]
            result = subprocess.run(check_cmd, capture_output=True, text=True, check=True)
            container_names = result.stdout.strip().split("\n") if result.stdout.strip() else []
            # Find any container with 'livekit' in the name
            livekit_container = next((name for name in container_names if "livekit" in name.lower()), None)

            if livekit_container:
                # Container is running - check if IP matches
                container_ip = self._get_livekit_container_ip()

                if container_ip and container_ip != local_ip:
                    # IP has changed - need to restart
                    logger.info(
                        f"🔄 IP changed: container has {container_ip}, current is {local_ip}. Restarting..."
                    )
                    return self._restart_livekit_container(compose_path, local_ip)
                else:
                    logger.debug(f"✅ LiveKit running with correct IP: {local_ip}")
                    return True, "LiveKit server is already running with correct IP"

            # 2. Container not running - start it
            logger.info("🚢 LiveKit server not found. Starting via docker compose...")
            logger.info(f"🌐 LiveKit will advertise IP: {local_ip}")

            env = os.environ.copy()
            env["LIVEKIT_NODE_IP"] = local_ip

            start_cmd = ["docker", "compose", "-f", str(compose_path), "up", "-d"]
            subprocess.run(start_cmd, check=True, capture_output=True, env=env)

            logger.info("✅ LiveKit server started successfully")
            return True, "LiveKit server started"

        except subprocess.CalledProcessError as e:
            error_msg = f"Docker error: {e.stderr if e.stderr else str(e)}"
            logger.error(f"❌ {error_msg}")
            return False, error_msg
        except Exception as e:
            error_msg = f"Failed to ensure LiveKit server: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return False, error_msg

    def _get_livekit_compose_path(self):
        """Get the path to the LiveKit docker-compose file.

        Returns:
            Path object to compose file, or None if not found
        """
        from importlib.resources import files
        from pathlib import Path

        compose_path = files("beavr_network") / "../../docker/docker-compose.livekit.yml"
        compose_path = compose_path.resolve() if hasattr(compose_path, "resolve") else str(compose_path)
        compose_path = Path(str(compose_path))

        if not compose_path.exists():
            return None
        return compose_path

    def _get_livekit_container_name(self) -> str | None:
        """Get the name of the running LiveKit container.

        Docker-compose names containers as "{project}-{service}-{n}" e.g. "docker-livekit-1"

        Returns:
            Container name, or None if not running
        """
        import subprocess

        try:
            check_cmd = ["docker", "ps", "--filter", "name=livekit", "--format", "{{.Names}}"]
            result = subprocess.run(check_cmd, capture_output=True, text=True, check=True)
            container_names = result.stdout.strip().split("\n") if result.stdout.strip() else []
            return next((name for name in container_names if "livekit" in name.lower()), None)
        except Exception:
            return None

    def _get_livekit_container_ip(self) -> str | None:
        """Get the LIVEKIT_NODE_IP from the running LiveKit container.

        Returns:
            The IP address configured in the container, or None if not running/found
        """
        import subprocess

        try:
            # First get the actual container name
            container_name = self._get_livekit_container_name()
            if not container_name:
                return None

            # Get environment variables from running container
            cmd = [
                "docker",
                "inspect",
                "--format",
                "{{range .Config.Env}}{{println .}}{{end}}",
                container_name,
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)

            # Parse LIVEKIT_NODE_IP from output
            for line in result.stdout.strip().split("\n"):
                if line.startswith("LIVEKIT_NODE_IP="):
                    return line.split("=", 1)[1]

            return None
        except subprocess.CalledProcessError:
            # Container not running or doesn't exist
            return None
        except Exception as e:
            logger.warning(f"Error inspecting LiveKit container: {e}")
            return None

    def _restart_livekit_container(self, compose_path, new_ip: str) -> tuple[bool, str]:
        """Stop and restart LiveKit container with new IP.

        Args:
            compose_path: Path to docker-compose file
            new_ip: New IP address to configure

        Returns:
            Tuple of (success, message)
        """
        import os
        import subprocess

        try:
            logger.info(f"🔄 Restarting LiveKit with new IP: {new_ip}")

            # Stop the existing container
            stop_cmd = ["docker", "compose", "-f", str(compose_path), "down"]
            subprocess.run(stop_cmd, check=True, capture_output=True)

            # Start with new IP
            env = os.environ.copy()
            env["LIVEKIT_NODE_IP"] = new_ip

            start_cmd = ["docker", "compose", "-f", str(compose_path), "up", "-d"]
            subprocess.run(start_cmd, check=True, capture_output=True, env=env)

            logger.info(f"✅ LiveKit restarted with IP: {new_ip}")
            return True, f"LiveKit restarted with IP {new_ip}"

        except subprocess.CalledProcessError as e:
            error_msg = f"Docker restart error: {e.stderr if e.stderr else str(e)}"
            logger.error(f"❌ {error_msg}")
            return False, error_msg
        except Exception as e:
            error_msg = f"Failed to restart LiveKit: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return False, error_msg

    def stop_livekit_server(self) -> tuple[bool, str]:
        """Stop the LiveKit Docker container.

        Returns:
            Tuple of (success, message)
        """
        import subprocess

        try:
            compose_path = self._get_livekit_compose_path()
            if not compose_path:
                return True, "LiveKit compose file not found (nothing to stop)"

            # Check if container is running first
            container_name = self._get_livekit_container_name()
            if not container_name:
                return True, "LiveKit container not running"

            # Stop the container
            stop_cmd = ["docker", "compose", "-f", str(compose_path), "down"]
            subprocess.run(stop_cmd, check=True, capture_output=True)

            logger.info("🛑 LiveKit server stopped")
            return True, "LiveKit server stopped"

        except subprocess.CalledProcessError as e:
            error_msg = f"Docker stop error: {e.stderr if e.stderr else str(e)}"
            logger.error(f"❌ {error_msg}")
            return False, error_msg
        except Exception as e:
            error_msg = f"Failed to stop LiveKit: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return False, error_msg

    def start_hardware_camera_streaming(
        self,
        camera_device: int | str = 0,
        resolution: tuple[int, int] = (640, 480),
        fps: int = 30,
        stream_port: int = 8080,
        livekit_node_ip: str | None = None,
    ) -> tuple[bool, str]:
        """Start hardware camera streaming via LiveKit.

        Args:
            camera_device: Camera device index or path (default: 0)
            resolution: (width, height) tuple
            fps: Frames per second
            stream_port: HTTP port for the stream viewer
            livekit_node_ip: IP to advertise via LiveKit. Pass Tailscale IP for remote mode.

        Returns:
            Tuple of (success, message)
        """
        spec = HardwareCameraStreamSpec.manual(
            camera_device,
            resolution=resolution,
            fps=fps,
            http_port=stream_port,
            room_name="hardware-camera",
            identity="hardware-camera",
        )
        return self.start_hardware_camera_streams([spec], livekit_node_ip=livekit_node_ip)

    def start_hardware_camera_streams(
        self,
        stream_specs: list[HardwareCameraStreamSpec],
        livekit_node_ip: str | None = None,
    ) -> tuple[bool, str]:
        """Start one or more hardware camera streams independently of teleop."""
        return self._hw_streams.start_streams(stream_specs, livekit_node_ip=livekit_node_ip)

    def hardware_camera_stream_statuses(self) -> list[HardwareCameraStreamStatus]:
        """Get status for active hardware camera streams."""
        return self._hw_streams.statuses()

    def start_hardware_video_recording(
        self,
        output_path: str | None = None,
        fps: int = 30,
    ) -> tuple[bool, str]:
        """Start recording debug video from every active hardware camera.

        Pipes raw BGR frames to ffmpeg's stdin. Uses the system ffmpeg (libx264)
        since Python's cv2 bundles its own FFmpeg without H.264 encoder.

        Shares the camera's FrameBuffer with LiveKit — non-consuming reads, no conflicts.
        """
        import shutil

        if self._hw_video_recording_active:
            return False, "Already recording"
        active_cameras = self._hw_streams.active_cameras()
        if not active_cameras:
            return False, "No hardware cameras connected — start streaming first"
        if not shutil.which("ffmpeg"):
            return False, "ffmpeg not found — run: sudo apt install ffmpeg"

        import datetime
        import subprocess
        import threading

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        multi_camera = len(active_cameras) > 1
        recorders: list[_HardwareVideoRecorder] = []
        try:
            for spec, camera in active_cameras:
                camera_output_path = self._hardware_video_output_path(
                    output_path=output_path,
                    timestamp=timestamp,
                    stream_id=spec.stream_id,
                    multi_camera=multi_camera,
                )
                width = int(getattr(camera, "width", spec.resolution[0]) or spec.resolution[0])
                height = int(getattr(camera, "height", spec.resolution[1]) or spec.resolution[1])
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "rawvideo",
                    "-vcodec",
                    "rawvideo",
                    "-s",
                    f"{width}x{height}",
                    "-pix_fmt",
                    "bgr24",
                    "-r",
                    str(fps),
                    "-i",
                    "pipe:0",
                    "-vcodec",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "23",
                    "-pix_fmt",
                    "yuv420p",
                    camera_output_path,
                ]
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
                recorders.append(
                    _HardwareVideoRecorder(
                        stream_id=spec.stream_id,
                        label=spec.label,
                        camera=camera,
                        output_path=camera_output_path,
                        proc=proc,
                        started_at=time.monotonic(),
                    )
                )
        except Exception as e:
            for recorder in recorders:
                try:
                    if recorder.proc.stdin:
                        recorder.proc.stdin.close()
                    recorder.proc.kill()
                except Exception:
                    pass
            return False, f"Failed to start ffmpeg: {e}"

        self._hw_video_recorders = {recorder.stream_id: recorder for recorder in recorders}
        self._hw_recorded_frame_count = 0
        self._hw_video_recording_started_at = time.monotonic()
        self._hw_video_recording_active = True
        for recorder in recorders:
            recorder.thread = threading.Thread(
                target=self._hw_video_recording_loop,
                args=(recorder,),
                daemon=True,
                name=f"HardwareVideoRecorder-{recorder.stream_id}",
            )
            recorder.thread.start()

        outputs = ", ".join(recorder.output_path for recorder in recorders)
        logger.info("🔴 Hardware debug video recording → %s", outputs)
        return True, f"Recording {len(recorders)} debug video stream(s)"

    def stop_hardware_video_recording(self) -> None:
        """Stop hardware debug video recording and finalize the MP4 files."""
        self._hw_video_recording_active = False
        recorders = list(self._hw_video_recorders.values())
        for recorder in recorders:
            if recorder.thread:
                recorder.thread.join(timeout=3.0)
                if recorder.thread.is_alive():
                    logger.warning("Hardware video recorder did not stop cleanly: %s", recorder.stream_id)
        for recorder in recorders:
            proc = recorder.proc
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=10.0)
            except Exception as e:
                logger.warning("ffmpeg finalization issue for %s: %s", recorder.stream_id, e)
                proc.kill()
            logger.info("🔴 Hardware debug video saved → %s", recorder.output_path)
        self._hw_recorded_frame_count = sum(recorder.frame_count for recorder in recorders)
        self._hw_video_recorders = {}
        self._hw_video_recording_started_at = None

    def hardware_video_recording_status(self) -> dict:
        """Return lightweight hardware video recording progress for the UI."""
        elapsed_s = (
            time.monotonic() - self._hw_video_recording_started_at
            if self._hw_video_recording_started_at is not None
            else 0.0
        )
        recorders = list(self._hw_video_recorders.values())
        frame_count = sum(recorder.frame_count for recorder in recorders) or self._hw_recorded_frame_count
        cameras = [
            {
                "stream_id": recorder.stream_id,
                "label": recorder.label,
                "output_path": recorder.output_path,
                "frame_count": recorder.frame_count,
                "fps": (
                    recorder.frame_count / (time.monotonic() - recorder.started_at)
                    if time.monotonic() > recorder.started_at
                    else 0.0
                ),
            }
            for recorder in recorders
        ]
        return {
            "active": self._hw_video_recording_active,
            "output_path": recorders[0].output_path if recorders else None,
            "outputs": {recorder.stream_id: recorder.output_path for recorder in recorders},
            "cameras": cameras,
            "camera_count": len(recorders),
            "frame_count": frame_count,
            "elapsed_s": elapsed_s,
            "fps": frame_count / elapsed_s if elapsed_s > 0 else 0.0,
        }

    def _hardware_video_output_path(
        self,
        *,
        output_path: str | None,
        timestamp: str,
        stream_id: str,
        multi_camera: bool,
    ) -> str:
        if output_path is None:
            if multi_camera:
                return f"/tmp/beavr_video_{timestamp}_{_safe_output_slug(stream_id)}.mp4"
            return f"/tmp/beavr_video_{timestamp}.mp4"

        path = Path(output_path)
        if not multi_camera:
            return str(path)
        suffix = path.suffix or ".mp4"
        return str(path.with_name(f"{path.stem}_{_safe_output_slug(stream_id)}{suffix}"))

    def start_hardware_dataset_recording(
        self,
        *,
        dataset_dir: str,
        robot_names: list[str],
        laterality: HandSide,
        fps: int = 30,
        repo_id: str | None = None,
        resume: bool = False,
        teleop_host: str | None = None,
        input_device: str | None = None,
    ) -> tuple[bool, str]:
        """Start recording hardware state, action, and camera frames as a LeRobot dataset."""
        if self._hw_dataset_recorder is not None and self._hw_dataset_recorder.active:
            return False, "Hardware dataset recording is already active"
        if not dataset_dir:
            return False, "No dataset directory configured"

        camera_sources = self._hardware_dataset_camera_sources()
        if not camera_sources:
            return False, "No active hardware camera streams; start camera streams before dataset recording"
        recorder = HardwareDatasetRecorder(
            dataset_dir=dataset_dir,
            robot_names=robot_names,
            laterality=laterality,
            camera_sources=camera_sources,
            fps=fps,
            repo_id=repo_id,
            resume=resume,
            teleop_host=teleop_host,
            input_device=input_device,
        )
        try:
            recorder.start()
        except Exception as exc:
            logger.exception("Failed to start hardware dataset recording")
            self._hw_dataset_recorder = None
            return False, str(exc)

        self._hw_dataset_recorder = recorder
        self._hw_dataset_output_path = str(recorder.dataset_dir)
        depth_count = sum(1 for source in camera_sources if source.record_depth)
        camera_text = f", {len(camera_sources)} camera(s)" if camera_sources else ", no cameras"
        if depth_count:
            camera_text = f"{camera_text}, {depth_count} depth stream(s)"
        return True, f"Recording LeRobot dataset to {recorder.dataset_dir}{camera_text}"

    def stop_hardware_dataset_recording(self) -> None:
        """Stop hardware LeRobot dataset capture and finalize it in the background."""
        recorder = self._hw_dataset_recorder
        if recorder is None:
            return
        try:
            recorder.stop(finalize_async=True)
            self._hw_dataset_recorder = recorder
            logger.info("📼 Hardware dataset finalization started → %s", recorder.dataset_dir)
        except Exception as exc:
            logger.warning("Hardware dataset finalization issue: %s", exc)
            self._hw_dataset_recorder = None

    def hardware_dataset_recording_status(self) -> dict:
        """Return lightweight hardware dataset recording progress for the UI."""
        if self._hw_dataset_recorder is None:
            return {
                "active": False,
                "dataset_dir": self._hw_dataset_output_path,
                "frame_count": 0,
                "skipped_frame_count": 0,
                "startup_skip_count": 0,
                "elapsed_s": 0.0,
                "fps": 0.0,
                "target_fps": 0.0,
                "queue_size": 0,
                "camera_count": 0,
                "robot_count": 0,
                "timing_invalid_count": 0,
                "schedule_lag_count": 0,
                "camera_reused_counts": {},
                "camera_stale_counts": {},
                "last_loop_duration_ms": 0.0,
                "last_error": None,
                "finalization_state": "idle",
                "finalization_active": False,
                "finalization_message": None,
                "finalization_last_error": None,
                "finalized_frame_count": 0,
            }
        return self._hw_dataset_recorder.status()

    def _start_dataset_action_playback(
        self,
        *,
        dataset_path: str,
        robot_names: list[str],
        laterality: HandSide,
        teleop_host: str | None = None,
        input_device: str | None = None,
        episode_index: int = 0,
        trace_path: str | None = None,
    ) -> tuple[bool, str]:
        """Replay a LeRobot episode through the active teleop interfaces."""
        if self._dataset_player is not None and self._dataset_player.status()["active"]:
            return False, "Dataset playback is already active"
        if not dataset_path:
            return False, "No playback dataset selected"

        player = DatasetActionPlayer(
            dataset_path=dataset_path,
            robot_names=robot_names,
            laterality=laterality,
            teleop_host=teleop_host,
            input_device=input_device,
            episode_index=episode_index,
            trace_path=trace_path,
        )
        try:
            player.start()
        except Exception as exc:
            logger.exception("Failed to start dataset playback")
            self._dataset_player = None
            return False, str(exc)

        self._dataset_player = player
        status = player.status()
        return (
            True,
            f"Replaying episode {episode_index}: {status['total_frames']} frames @ {status['fps']}fps",
        )

    def _stop_dataset_action_playback(self) -> None:
        """Stop dataset playback if active."""
        player = self._dataset_player
        if player is None:
            return
        try:
            player.stop()
        finally:
            self._dataset_player = None

    def _dataset_action_playback_status(self) -> dict:
        """Return dataset playback status using UI-compatible keys."""
        if self._dataset_player is None:
            return {
                "is_playing": False,
                "is_paused": False,
                "dataset_path": "",
                "episode_index": 0,
                "current_frame": 0,
                "total_frames": 0,
                "fps": 30,
                "progress": 0.0,
                "last_error": None,
            }

        status = self._dataset_player.status()
        return {
            "is_playing": status["active"],
            "is_paused": status["paused"],
            "dataset_path": status["dataset_path"],
            "episode_index": status["episode_index"],
            "current_frame": status["current_frame"],
            "total_frames": status["total_frames"],
            "fps": status["fps"],
            "progress": status["progress"],
            "last_error": status["last_error"],
        }

    def _hardware_dataset_camera_sources(self) -> list[HardwareCameraSource]:
        camera_sources: list[HardwareCameraSource] = []
        for spec, camera in self._hw_streams.active_cameras():
            width = int(getattr(camera, "width", spec.resolution[0]) or spec.resolution[0])
            height = int(getattr(camera, "height", spec.resolution[1]) or spec.resolution[1])
            source_name = make_camera_feature_name(spec.stream_id, spec.label)
            record_depth = bool(spec.record_depth)
            record_confidence = (
                record_depth and spec.camera_type == CAMERA_TYPE_REALSENSE and bool(spec.enable_confidence)
            )
            calibration_metadata = None
            get_calibration_metadata = getattr(camera, "get_calibration_metadata", None)
            if callable(get_calibration_metadata):
                calibration_metadata = get_calibration_metadata()
            camera_sources.append(
                HardwareCameraSource(
                    name=source_name,
                    label=spec.label,
                    camera=camera,
                    image_size=(height, width),
                    stream_id=spec.stream_id,
                    camera_type=spec.camera_type,
                    device=spec.device,
                    fps=spec.fps,
                    calibration_metadata=calibration_metadata,
                    record_depth=record_depth,
                    depth_name=source_name if record_depth else None,
                    depth_size=(height, width) if record_depth else None,
                    depth_metadata=_depth_metadata_for_spec(spec) if record_depth else None,
                    record_confidence=record_confidence,
                    record_depth_video=False,
                    depth_video_name=None,
                )
            )
        return camera_sources

    def _hw_video_recording_loop(self, recorder: _HardwareVideoRecorder) -> None:
        """Background thread: read from shared camera buffer and pipe BGR frames to ffmpeg."""
        import cv2

        proc = recorder.proc
        last_frame = None
        while self._hw_video_recording_active:
            frame = recorder.camera.async_read(timeout_ms=50)
            if frame is None or frame is last_frame:
                time.sleep(0.002)
                continue
            last_frame = frame
            bgr = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
            try:
                proc.stdin.write(bgr.tobytes())
                recorder.frame_count += 1
            except BrokenPipeError:
                logger.warning("ffmpeg pipe closed unexpectedly for %s", recorder.stream_id)
                break

    def stop_hardware_camera_streaming(self) -> None:
        """Stop hardware camera streaming."""
        self._hw_streams.stop_all()
        logger.info("📹 Hardware camera streaming stopped")

    @property
    def state(self) -> SessionState:
        """Get current session state."""
        return self._state

    @property
    def status(self) -> SessionStatus:
        """Get comprehensive session status."""
        return SessionStatus(
            state=self._state,
            sim_running=self._pm.is_running("sim"),
            teleop_running=self._pm.is_running("teleop"),
            message=self._get_status_message(),
            error=self._error_message,
            info=self._current_info,
        )

    def _get_status_message(self) -> str:
        """Get human-readable status message."""
        messages = {
            SessionState.IDLE: "Ready to start",
            SessionState.STARTING_SIM: "Starting simulation server...",
            SessionState.WAITING_FOR_SIM: "Waiting for sim server to be ready...",
            SessionState.STARTING_TELEOP: "Starting teleop client...",
            SessionState.RUNNING: "Session running",
            SessionState.STOPPING: "Stopping session...",
            SessionState.ERROR: f"Error: {self._error_message}",
        }
        return messages.get(self._state, "Unknown state")

    def start_session(
        self,
        robot_names: list[str],
        scene: SceneId | None,
        laterality: HandSide,
        sim_config: SimServerConfig | None = None,
        teleop_config: TeleopClientConfig | None = None,
        livekit_node_ip: str | None = None,
    ) -> tuple[bool, str]:
        """Start a complete teleop session.

        Args:
            robot_names: List of robot config names (e.g., ["arm_xarm7", "gripper_xarm7"])
            scene: Scene to load (None for hardware mode)
            laterality: Hand laterality enum
            sim_config: Optional custom sim server config (None for hardware mode)
            teleop_config: Optional custom teleop client config

        Returns:
            Tuple of (success, message)
        """
        if self._state == SessionState.RUNNING:
            return False, "Session already running"

        if self._state not in (SessionState.IDLE, SessionState.ERROR):
            return False, f"Cannot start from state: {self._state.value}"

        self._error_message = None
        teleop_config = teleop_config or TeleopClientConfig()

        # Determine if we're in simulation or hardware mode
        use_sim = teleop_config.sim_env

        if use_sim:
            # Simulation mode - require sim_config and scene
            sim_config = sim_config or SimServerConfig()
            sim_config.robot_names = robot_names
            sim_config.laterality = laterality
            if livekit_node_ip:
                sim_config.livekit_node_ip = livekit_node_ip
        else:
            # Hardware mode - no sim server needed
            logger.info("🔧 Hardware mode: Skipping simulation server")
            sim_config = None

        # Build session config
        self._current_config = SessionConfig(
            robot_names=robot_names,
            scene=scene,
            laterality=laterality,
            sim=sim_config or SimServerConfig(),  # Use default for config storage
            teleop=teleop_config,
        )
        self._current_info = SessionInfo.from_config(self._current_config)

        # Convert laterality to string for CLI args
        laterality_str = laterality.name

        try:
            discovery = None

            if use_sim:
                # ============================================================
                # SIMULATION MODE: Start sim server and fetch discovery
                # ============================================================

                # Step 0: If streaming is enabled, ensure LiveKit is running
                if sim_config.enable_streaming:
                    success, msg = self.ensure_livekit_server(node_ip=livekit_node_ip)
                    if not success:
                        self._state = SessionState.ERROR
                        self._error_message = f"LiveKit setup failed: {msg}"
                        return False, self._error_message

                # Step 1: Start sim server
                self._state = SessionState.STARTING_SIM
                success, msg = self._pm.start_sim(
                    scene=scene,
                    config=sim_config,
                )
                if not success:
                    self._state = SessionState.ERROR
                    self._error_message = f"Failed to start sim: {msg}"
                    return False, self._error_message

                # Step 2: Wait for sim to be ready using shared utility
                self._state = SessionState.WAITING_FOR_SIM
                is_ready = wait_for_server_ready(
                    host=DEFAULT_DESKTOP_HOST,
                    port=sim_config.discovery_port,
                    timeout_sec=self.SIM_STARTUP_TIMEOUT_SEC,
                    check_interval_sec=self.SIM_READY_CHECK_INTERVAL_SEC,
                    is_alive_callback=lambda: self._pm.is_running("sim"),
                    command=DiscoveryCommand,
                )
                if not is_ready:
                    self._pm.stop("sim")
                    self._state = SessionState.ERROR
                    self._error_message = "Sim server failed to become ready"
                    return False, self._error_message

                # Step 3: Fetch discovery info
                logger.info("🔍 Fetching simulation discovery info...")
                discovery_raw = fetch_discovery_info(
                    host=DEFAULT_DESKTOP_HOST,
                    port=sim_config.discovery_port,
                    command=DiscoveryCommand.GET_DISCOVERY,
                )
                discovery = SimDiscovery.from_json(discovery_raw)
                logger.debug(f"✅ Discovery info: {discovery}")
            else:
                # ============================================================
                # HARDWARE MODE: Skip sim server, connect directly to hardware
                # ============================================================
                logger.info("🤖 Hardware mode: Connecting directly to physical robots")

            # Step 4: Stop VR monitor before teleop binds the port
            stop_vr_monitor()
            logger.debug("🛑 VR monitor stopped (teleop will bind port)")

            # Step 5: Start teleop client (both modes)
            self._state = SessionState.STARTING_TELEOP
            success, msg = self._pm.start_teleop(
                robot_names=robot_names,
                laterality=laterality_str,
                config=teleop_config,
                discovery=discovery,
            )
            if not success:
                if use_sim:
                    self._pm.stop("sim")
                self._state = SessionState.ERROR
                self._error_message = f"Failed to start teleop: {msg}"
                return False, self._error_message

            # Step 5: Wait for teleop to be ready
            is_teleop_ready = wait_for_server_ready(
                host=DEFAULT_DESKTOP_HOST,
                port=TeleopPorts.READY,
                timeout_sec=self.SIM_STARTUP_TIMEOUT_SEC,
                check_interval_sec=self.SIM_READY_CHECK_INTERVAL_SEC,
                is_alive_callback=lambda: self._pm.is_running("teleop"),
                command=HandshakeCommand,
            )
            if not is_teleop_ready:
                self._pm.stop_all()
                self._state = SessionState.ERROR
                self._error_message = "Teleop failed to become ready"
                return False, self._error_message

            # Step 6: If recording is enabled (sim mode only), pause robot
            if use_sim and sim_config.enable_recording:
                logger.info("📼 Recording enabled - pausing robot...")
                self.send_teleop_command(Command.pause, use_handshake=True)

            # Step 7: Initialize SimSettingsClient (sim mode only)
            self._state = SessionState.RUNNING
            if use_sim:
                self._settings_client = SimSettingsClient(
                    host=DEFAULT_DESKTOP_HOST,
                    port=sim_config.settings_port,
                )
            else:
                self._settings_client = None

            # Persist session info for orphan recovery
            session_stream_cameras: list[str] = []
            if use_sim and sim_config.stream_cameras is not None:
                session_stream_cameras = list(sim_config.stream_cameras)
            elif use_sim and sim_config.stream_camera:
                session_stream_cameras = [sim_config.stream_camera]

            self._pm.save_session_file(
                {
                    "robot_names": robot_names,
                    "scene": scene.value if scene else None,
                    "laterality": laterality_str,
                    "hardware_mode": not use_sim,
                    "streaming_enabled": bool(sim_config.enable_streaming) if use_sim else False,
                    "stream_port": sim_config.stream_port if use_sim else 8080,
                    "stream_host": sim_config.livekit_node_ip if use_sim else None,
                    "stream_cameras": session_stream_cameras,
                    "stream_ports": list(sim_config.stream_ports or []) if use_sim else [],
                }
            )

            mode_str = "simulation" if use_sim else "hardware"
            logger.info(f"🚀 Session started ({mode_str}): {', '.join(robot_names)} ({laterality_str})")
            return True, f"Session started successfully ({mode_str} mode)"

        except Exception as e:
            self._state = SessionState.ERROR
            self._error_message = str(e)
            logger.exception("Error starting session")
            return False, str(e)

    def stop_session(self) -> tuple[bool, str]:
        """Stop all session components.

        Returns:
            Tuple of (success, message)
        """
        if self._state == SessionState.IDLE:
            return True, "No session to stop"

        self._hold_command_sources_before_stop("session stop")
        self._state = SessionState.STOPPING

        self._stop_dataset_action_playback()

        # Finalize active recordings only after motion has been paused.
        self._stop_sim_recording_before_shutdown()
        self.stop_hardware_dataset_recording()

        # Stop in reverse order (teleop first, then sim if running)
        teleop_result = self._pm.stop("teleop")

        # Only stop sim if it was actually running
        if self._pm.is_running("sim"):
            sim_result = self._pm.stop("sim")
        else:
            sim_result = (True, "Sim not running (hardware mode)")

        # Stop hardware video recording before streaming (releases writer before camera)
        self.stop_hardware_video_recording()

        # Stop hardware camera streaming if running
        self.stop_hardware_camera_streaming()

        # Clear session file (no longer needed for orphan recovery)
        self._pm.clear_session_file()

        # Restart VR monitor now that teleop has released the port
        start_vr_monitor()
        logger.debug("🟢 VR monitor restarted")

        self._state = SessionState.IDLE
        self._current_config = None
        self._current_info = None
        self._settings_client = None

        if teleop_result[0] and sim_result[0]:
            logger.info("🛑 Session stopped")
            return True, "Session stopped"
        else:
            errors = []
            if not teleop_result[0]:
                errors.append(f"teleop: {teleop_result[1]}")
            if not sim_result[0]:
                errors.append(f"sim: {sim_result[1]}")
            return False, f"Some components failed to stop: {'; '.join(errors)}"

    def reconnect_to_session(self, orphan_data: dict) -> tuple[bool, str]:
        """Reconnect to an orphaned session from a previous run.

        Adopts existing processes and restores orchestrator state.

        Args:
            orphan_data: Dict from ProcessManager.detect_orphan_session()

        Returns:
            Tuple of (success, message)
        """
        if self._state == SessionState.RUNNING:
            return False, "Session already running"

        config = orphan_data.get("config", {})
        if not self._pm.adopt_processes(orphan_data):
            return False, "No live processes to adopt"

        # Restore minimal session info
        scene = config.get("scene")
        self._current_info = SessionInfo(
            robots=config.get("robot_names", []),
            scene=SceneId(scene) if scene else None,
            laterality=HandSide[config.get("laterality", "right")],
            streaming_enabled=bool(config.get("streaming_enabled", False)),
            stream_port=int(config.get("stream_port", 8080)),
            stream_host=config.get("stream_host"),
            stream_cameras=list(config.get("stream_cameras") or []),
            stream_ports=list(config.get("stream_ports") or []),
        )
        self._state = SessionState.RUNNING

        robot_str = ", ".join(config.get("robot_names", ["unknown"]))
        mode_str = "hardware" if config.get("hardware_mode") else "simulation"
        logger.info(f"🔄 Reconnected to orphan session ({mode_str}): {robot_str}")
        return True, f"Reconnected to existing session ({mode_str} mode)"

    def next_episode(self, paused: bool = True) -> tuple[bool, str]:
        """Trigger next episode in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(SimSettingsCommand.EPISODE_NEXT, payload={"paused": paused})
        if res.error:
            return False, res.error
        return True, f"Started episode {res.data.get('episode_id')}"

    def redo_episode(self, paused: bool = True) -> tuple[bool, str]:
        """Trigger redo episode in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(SimSettingsCommand.EPISODE_REDO, payload={"paused": paused})
        if res.error:
            return False, res.error
        return True, f"Redoing episode {res.data.get('episode_id')}"

    def start_recording(self, paused: bool = False) -> tuple[bool, str]:
        """Start recording session in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(
            SimSettingsCommand.START_RECORDING, payload={"paused": paused}
        )
        if res.error:
            return False, res.error
        return True, f"Recording started (episode {res.data.get('episode_id')})"

    def pause_recording(self) -> tuple[bool, str]:
        """Pause recording in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(SimSettingsCommand.EPISODE_PAUSE)
        if res.error:
            return False, res.error
        return True, "Recording paused"

    def resume_recording(self) -> tuple[bool, str]:
        """Resume recording in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(SimSettingsCommand.EPISODE_RESUME)
        if res.error:
            return False, res.error
        return True, "Recording resumed"

    def stop_recording(self) -> tuple[bool, str]:
        """Stop recording and finalize dataset.

        This saves the current episode and properly closes the parquet writers,
        ensuring the LeRobot dataset is valid and can be loaded later.
        """
        if not self._settings_client:
            return False, "Session not running"

        self._hold_command_sources_before_stop("recording stop")
        res = self._settings_client.send_command(SimSettingsCommand.STOP_RECORDING)
        if res.error:
            return False, res.error
        finalized = res.data.get("finalized", False)
        msg = "Recording stopped and dataset finalized" if finalized else "Recording stopped"

        return True, msg

    def _hold_command_sources_before_stop(self, reason: str) -> None:
        """Best-effort command hold before finalizing recordings or shutting down."""
        if self._state not in (SessionState.RUNNING, SessionState.ERROR):
            return

        if self._dataset_player is not None:
            self._dataset_player.pause()

        logger.info("Stopping command sends before %s", reason)
        ok, msg = self.send_teleop_command(Command.pause, use_handshake=False)
        if not ok:
            logger.warning("Failed to broadcast pause before %s: %s", reason, msg)

        logger.info("Waiting for pause acknowledgments before %s", reason)
        ok, msg = self.send_teleop_command(Command.pause, use_handshake=True)
        if not ok:
            logger.warning("Failed to confirm command hold before %s: %s", reason, msg)

    def _stop_sim_recording_before_shutdown(self) -> None:
        """Best-effort sim dataset finalization before stopping the sim process."""
        if (
            not self._settings_client
            or not self._current_config
            or not self._current_config.sim.enable_recording
        ):
            return

        res = self._settings_client.send_command(SimSettingsCommand.STOP_RECORDING)
        if res.error:
            logger.warning("Failed to finalize sim recording before session stop: %s", res.error)

    def push_to_hub(self) -> tuple[bool, str]:
        """Push the current dataset to the Hugging Face Hub.

        Returns:
            Tuple of (success, message)
        """
        if not self._settings_client:
            return False, "Session not running"

        logger.info("Requesting push to Hub")
        res = self._settings_client.send_command(SimSettingsCommand.PUSH_TO_HUB)

        if res.error:
            return False, res.error

        return True, res.message or "Successfully started push to Hub"

    def validate_hub_access(self, repo_id: str) -> tuple[bool, str]:
        """Validate HF Hub access before recording starts.

        Args:
            repo_id: The Hugging Face repo ID (e.g., 'user/dataset-name')

        Returns:
            Tuple of (success, message)
        """
        if not self._settings_client:
            return False, "Session not running"

        res = self._settings_client.send_command(
            SimSettingsCommand.VALIDATE_HUB_ACCESS,
            payload={"repo_id": repo_id},
        )

        if res.error:
            return False, res.error

        return res.success, res.message or "Unknown result"

    def get_episode_status(self) -> dict:
        """Get current episode status from simulation."""
        if not self._settings_client:
            return {"error": "Session not running"}
        res = self._settings_client.send_command(SimSettingsCommand.GET_EPISODE_STATUS)
        if res.error:
            return {"error": res.error}
        return res.data

    def get_task_status(self) -> dict:
        """Get the latest task completion/reward status from simulation."""
        if not self._settings_client:
            return {"error": "Session not running"}
        res = self._settings_client.send_command(SimSettingsCommand.GET_TASK_STATUS)
        if res.error:
            return {"error": res.error}
        return res.data

    def get_session_info(self) -> SessionInfo | None:
        """Get information about the current session."""
        return self._current_info

    def start_playback(
        self,
        dataset_path: str,
        episode_index: int = 0,
        trace_path: str | None = None,
    ) -> tuple[bool, str]:
        """Start playback of an episode as a teleop input source.

        Args:
            dataset_path: Path to the LeRobot dataset directory
            episode_index: Index of the episode to play

        Returns:
            Tuple of (success, message)
        """
        if self._state != SessionState.RUNNING or self._current_config is None:
            return False, "Session not running"

        teleop_config = self._current_config.teleop
        return self._start_dataset_action_playback(
            dataset_path=dataset_path,
            robot_names=self._current_config.robot_names,
            laterality=self._current_config.laterality,
            teleop_host=teleop_config.host_address,
            input_device=teleop_config.input_device,
            episode_index=episode_index,
            trace_path=trace_path,
        )

    def stop_playback(self) -> tuple[bool, str]:
        """Stop the current playback input source.

        Returns:
            Tuple of (success, message)
        """
        if self._dataset_player is not None:
            self._dataset_player.pause()
            self.send_teleop_command(Command.pause, use_handshake=True)
        self._stop_dataset_action_playback()
        return True, "Playback stopped"

    def pause_playback(self) -> tuple[bool, str]:
        """Pause the current playback."""
        if self._dataset_player is None:
            return False, "Playback not running"

        self._dataset_player.pause()
        ok, msg = self.send_teleop_command(Command.pause, use_handshake=True)
        if not ok:
            return True, f"Playback paused locally; robot pause command failed: {msg}"

        return True, "Playback paused"

    def resume_playback(self) -> tuple[bool, str]:
        """Resume the current playback."""
        if self._dataset_player is None:
            return False, "Playback not running"

        ok, msg = self.send_teleop_command(Command.resume, use_handshake=True)
        if not ok:
            return False, f"Robot resume failed; playback remains paused: {msg}"
        self._dataset_player.resume()

        return True, "Playback resumed"

    def get_playback_status(self) -> dict:
        """Get the current playback status.

        Returns:
            Dict with playback status info
        """
        return self._dataset_action_playback_status()

    def prepare_for_episode(self) -> tuple[bool, str]:
        """Pause robot in preparation for a new episode.

        This should be called at the start of a transition (e.g., when the countdown begins).
        Homing is not needed here because task.reset() handles initial positioning.
        """
        logger.info("🎬 Preparing for episode: pausing...")
        return self.send_teleop_command(Command.pause, use_handshake=True)

    def finish_episode_transition(self) -> tuple[bool, str]:
        """Reset coordinates and resume teleop for a new episode.

        This should be called after the transition/countdown is complete.
        """

        logger.info("Finishing episode transition: resetting and resuming...")

        self.send_teleop_command(Command.reset, use_handshake=True)
        return self.send_teleop_command(Command.resume, use_handshake=True)

    def send_teleop_command(self, command: Command, use_handshake: bool = False) -> tuple[bool, str]:
        """Send a high-level command to the teleop system.

        Args:
            command: The command to send (resume, pause, reset, home)
            use_handshake: Whether to use handshake for delivery confirmation.
                          If True, will use send_teleop_command_with_handshake.

        Returns:
            tuple: (success, message)
        """
        # TODO: Sometimes resetting episodes makes the arm use the cached action as the first action after
        # episode resets, we need to improve resetting, episode transition flows
        if use_handshake:
            # Map Command to HandshakeCommand
            from beavr_configs.teleop.protocol import HandshakeCommand

            mapping = {
                Command.resume: HandshakeCommand.RESUME,
                Command.pause: HandshakeCommand.PAUSE,
                Command.reset: HandshakeCommand.RESET,
                Command.home: HandshakeCommand.HOME,
            }
            handshake_cmd = mapping.get(command)
            if handshake_cmd:
                return self.send_teleop_command_with_handshake(handshake_cmd)

        if self._state != SessionState.RUNNING and not (
            command == Command.pause and self._state in (SessionState.ERROR, SessionState.STOPPING)
        ):
            return False, "Session not running"

        import zmq

        context = zmq.Context.instance()
        socket = context.socket(zmq.PUB)
        # Using a small linger to avoid hanging on close
        socket.setsockopt(zmq.LINGER, 100)

        try:
            # Send CommandMessage to 'teleop_state' topic
            from beavr_configs.teleop import definitions
            from beavr_configs.teleop.protocol import TeleopPorts
            from beavr_network.schemas.message_builder import CommandMessageBuilder

            session = self._pm.teleop_session
            host = session.teleop_host if session else DEFAULT_DESKTOP_HOST

            # Use dedicated TELEOP_STATE port from protocol
            port = TeleopPorts.TELEOP_STATE
            socket.connect(f"tcp://{host}:{port}")

            topic = definitions.TELEOP_STATE

            # Build CommandMessage FlatBuffer
            builder = CommandMessageBuilder()
            cmd_msg = builder.build_command_message(command)

            socket.send_string(topic, zmq.SNDMORE)
            socket.send(cmd_msg)

            logger.info(f"Sent {command.name} command to {topic}")
            return True, f"Sent {command.name} to teleop"

        except Exception as e:
            logger.error(f"Failed to send teleop command: {e}")
            return False, str(e)
        finally:
            socket.close()

    def send_teleop_command_with_handshake(
        self, command: HandshakeCommand, timeout: float = 3.0
    ) -> tuple[bool, str]:
        """Send a teleop command and wait for acknowledgments from all components.

        This ensures that all components (arm/hand operators and interfaces)
        have received and acknowledged the command before proceeding.

        Args:
            command: The HandshakeCommand to send (e.g., HandshakeCommand.RESET)
            timeout: Maximum time to wait for acknowledgment (default: 3.0 seconds)

        Returns:
            Tuple of (success, message)
        """
        from beavr_configs.teleop.protocol import (
            HandshakeType,
        )
        from beavr_network.network.handshake import HandshakeCoordinator

        if self._state != SessionState.RUNNING and not (
            command == HandshakeCommand.PAUSE and self._state in (SessionState.ERROR, SessionState.STOPPING)
        ):
            return False, "Session not running"

        # Send the command via the regular send_teleop_command first
        try:
            cmd_enum = Command[command.name.lower()]
        except KeyError:
            return False, f"No corresponding Command enum for HandshakeCommand.{command.name}"

        result, msg = self.send_teleop_command(cmd_enum)
        if not result:
            return False, f"Failed to send command {command}: {msg}"

        # Wait for acknowledgment from each component handshake server
        try:
            session = self._pm.teleop_session
            if not session:
                return False, "Teleop session not found"

            # 1. Identify all components that have handshake servers
            # Operators
            operator_configs = [
                c
                for c in session.components
                if ComponentType.operator in c.type.lower() and hasattr(c, PortName.HANDSHAKE)
            ]
            # Interfaces
            interface_configs = [
                c
                for c in session.components
                if ComponentType.interface in c.type.lower() and hasattr(c, PortName.HANDSHAKE)
            ]

            coordinator = HandshakeCoordinator.get_instance()
            server_ids = []

            # 2. Register each operator's handshake server
            for config in operator_configs:
                server_id = f"{config.operator_name}_{HandshakeType.OPERATOR.value}"
                server_ids.append(server_id)
                if not coordinator.is_subscriber_registered(server_id):
                    # Use component-specific host (e.g., 127.0.0.1 for local integration tests)
                    coordinator.register_subscriber(server_id, config.host, config.handshake_port)

            # 3. Register each interface's handshake server
            for config in interface_configs:
                # Name property for HandInterface is robot_name_SIDE
                # We need to construct the name as it appears in the Interface component
                if "hand" in config.type.lower() or "gripper" in config.type.lower():
                    # HandInterfaceConfig doesn't have robot_name directly in some contexts, but it should in TeleopComponentConfig
                    name = f"{config.robot_name}_{config.hand_side.name}"
                else:
                    name = config.robot_name

                server_id = f"{name}_{HandshakeType.INTERFACE.value}"
                server_ids.append(server_id)
                if not coordinator.is_subscriber_registered(server_id):
                    coordinator.register_subscriber(server_id, config.host, config.handshake_port)

            if not server_ids:
                logger.warning(f"No components found for {command} handshake.")
                return True, f"{command} sent (no components to acknowledge)"

            # 4. Request acknowledgments from all components
            logger.info(
                f"Waiting for {command} acknowledgment from {len(server_ids)} components: {', '.join(server_ids)}..."
            )
            success = coordinator.request_acknowledgments(server_ids, timeout=timeout, ping=command.encode())

            if success:
                logger.info(f"{command} command acknowledged by all components")
                return True, f"{command} acknowledged"
            else:
                msg = f"{command} sent but acknowledgment timed out"
                logger.warning(f"{msg}")
                # We return True here because the command WAS sent, and we don't want to
                # block the entire session flow if one component is lagging.
                return True, msg

        except Exception as e:
            logger.error(f"Error in handshake: {e}")
            return False, str(e)
