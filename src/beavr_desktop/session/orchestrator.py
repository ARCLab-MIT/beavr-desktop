import json
import logging
from dataclasses import dataclass, field
from enum import Enum

import zmq
from beavr_configs.core.enums import Command, HandSide
from beavr_configs.desktop.schemas import SessionConfig
from beavr_configs.sim.protocol import DiscoveryCommand, SceneId, SimSettingsCommand
from beavr_configs.sim.schemas import ComposedRobot, SimResponse, SimServerConfig
from beavr_configs.teleop.protocol import TeleopCommand, TeleopPorts
from beavr_configs.teleop.schemas import TeleopClientConfig
from beavr_network.network.utils import wait_for_server_ready

from .manager import ProcessManager

logger = logging.getLogger(__name__)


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

    @property
    def laterality_str(self) -> str:
        """Get string representation of laterality."""
        return self.laterality.name

    @classmethod
    def from_config(cls, config: SessionConfig) -> "SessionInfo":
        """Create SessionInfo from a SessionConfig."""
        return cls(
            robots=config.robot_names,
            scene=config.scene,
            laterality=config.laterality,
            sim_host=config.sim.host,
            discovery_port=config.sim.discovery_port,
            observation_port=config.sim.observation_port,
            action_port=config.sim.action_port,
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

    def ensure_livekit_server(self) -> tuple[bool, str]:
        """Ensure the LiveKit Docker container is running.

        Returns:
            Tuple of (success, message)
        """
        import subprocess

        try:
            # 1. Check if container is already running
            check_cmd = ["docker", "ps", "--filter", "name=livekit", "--format", "{{.Names}}"]
            result = subprocess.run(check_cmd, capture_output=True, text=True, check=True)

            if "livekit" in result.stdout:
                return True, "LiveKit server is already running"

            # 2. If not running, attempt to start it
            logger.info("🚢 LiveKit server not found. Attempting to start via docker compose...")

            # Find docker-compose.livekit.yml in beavr-network package
            from importlib.resources import files

            compose_path = files("beavr_network") / "../../docker/docker-compose.livekit.yml"
            # Resolve to actual path
            compose_path = compose_path.resolve() if hasattr(compose_path, "resolve") else str(compose_path)

            from pathlib import Path

            compose_path = Path(str(compose_path))

            if not compose_path.exists():
                return False, f"Could not find LiveKit compose file at {compose_path}"

            start_cmd = ["docker", "compose", "-f", str(compose_path), "up", "-d"]
            subprocess.run(start_cmd, check=True, capture_output=True)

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
        composed_robot: ComposedRobot,
        laterality: HandSide,
        sim_config: SimServerConfig | None = None,
        teleop_config: TeleopClientConfig | None = None,
    ) -> tuple[bool, str]:
        """Start a complete teleop session.

        Args:
            composed_robot: The composed robot to use
            laterality: Hand laterality enum
            sim_config: Optional custom sim server config
            teleop_config: Optional custom teleop client config

        Returns:
            Tuple of (success, message)
        """
        if self._state == SessionState.RUNNING:
            return False, "Session already running"

        if self._state not in (SessionState.IDLE, SessionState.ERROR):
            return False, f"Cannot start from state: {self._state.value}"

        self._error_message = None
        sim_config = sim_config or SimServerConfig()
        teleop_config = teleop_config or TeleopClientConfig()

        # Build session config
        self._current_config = SessionConfig(
            robot_names=composed_robot.robot_names,
            scene=composed_robot.scene,
            laterality=laterality,
            sim=sim_config,
            teleop=teleop_config,
        )
        self._current_info = SessionInfo.from_config(self._current_config)

        # Convert laterality to string for CLI args
        laterality_str = laterality.name

        try:
            # Step 0: If streaming is enabled, ensure LiveKit is running
            if sim_config.enable_streaming:
                success, msg = self.ensure_livekit_server()
                if not success:
                    self._state = SessionState.ERROR
                    self._error_message = f"LiveKit setup failed: {msg}"
                    return False, self._error_message

            # Step 1: Start sim server
            self._state = SessionState.STARTING_SIM
            success, msg = self._pm.start_sim(
                scene=composed_robot.scene,
                config=sim_config,
            )
            if not success:
                self._state = SessionState.ERROR
                self._error_message = f"Failed to start sim: {msg}"
                return False, self._error_message

            # Step 2: Wait for sim to be ready using shared utility
            self._state = SessionState.WAITING_FOR_SIM
            is_ready = wait_for_server_ready(
                host="127.0.0.1",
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

            # Step 3: Start teleop client
            self._state = SessionState.STARTING_TELEOP
            success, msg = self._pm.start_teleop(
                robot_names=composed_robot.robot_names,
                laterality=laterality_str,
                config=teleop_config,
            )
            if not success:
                self._pm.stop("sim")
                self._state = SessionState.ERROR
                self._error_message = f"Failed to start teleop: {msg}"
                return False, self._error_message

            # Step 4: Wait for teleop to be ready
            is_teleop_ready = wait_for_server_ready(
                host="127.0.0.1",
                port=TeleopPorts.READY,
                timeout_sec=self.SIM_STARTUP_TIMEOUT_SEC,
                check_interval_sec=self.SIM_READY_CHECK_INTERVAL_SEC,
                is_alive_callback=lambda: self._pm.is_running("teleop"),
                command=TeleopCommand,
            )
            if not is_teleop_ready:
                self._pm.stop_all()
                self._state = SessionState.ERROR
                self._error_message = "Teleop failed to become ready"
                return False, self._error_message

            # Step 5: If recording is enabled, pause teleop until user clicks Start Recording
            if sim_config.enable_recording:
                self.send_teleop_command(Command.pause)
                logger.info("📼 Recording enabled - teleop paused until Start Recording")

            self._state = SessionState.RUNNING
            self._settings_client = SimSettingsClient(
                host="127.0.0.1",
                port=sim_config.settings_port,
            )
            logger.info(f"🚀 Session started: {composed_robot.name} ({laterality_str})")
            return True, "Session started successfully"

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

        self._state = SessionState.STOPPING

        # Stop in reverse order (teleop first, then sim)
        teleop_result = self._pm.stop("teleop")
        sim_result = self._pm.stop("sim")

        self._state = SessionState.IDLE
        self._current_config = None
        self._current_info = None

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

    def next_episode(self, paused: bool = True) -> tuple[bool, str]:
        """Trigger next episode in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(SimSettingsCommand.EPISODE_NEXT, payload={"paused": paused})
        if res.error:
            return False, res.error
        return True, f"Started episode {res.data.get('episode_id')}"

    def redo_episode(self) -> tuple[bool, str]:
        """Trigger redo episode in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(SimSettingsCommand.EPISODE_REDO)
        if res.error:
            return False, res.error
        return True, f"Redoing episode {res.data.get('episode_id')}"

    def start_recording(self) -> tuple[bool, str]:
        """Start recording session in simulation."""
        if not self._settings_client:
            return False, "Session not running"
        res = self._settings_client.send_command(SimSettingsCommand.START_RECORDING)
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
        res = self._settings_client.send_command(SimSettingsCommand.STOP_RECORDING)
        if res.error:
            return False, res.error
        finalized = res.data.get("finalized", False)
        msg = "Recording stopped and dataset finalized" if finalized else "Recording stopped"
        return True, msg

    def push_to_hub(self) -> tuple[bool, str]:
        """Push the current dataset to the Hugging Face Hub.

        Returns:
            Tuple of (success, message)
        """
        if not self._settings_client:
            return False, "Session not running"

        logger.info("☁️ Requesting push to Hub")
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

    def start_playback(self, dataset_path: str, episode_index: int = 0) -> tuple[bool, str]:
        """Start playback of an episode from a dataset.

        Args:
            dataset_path: Path to the LeRobot dataset directory
            episode_index: Index of the episode to play

        Returns:
            Tuple of (success, message)
        """
        if not self._settings_client:
            return False, "Session not running"

        res = self._settings_client.send_command(
            SimSettingsCommand.PLAYBACK_EPISODE,
            payload={"dataset_path": dataset_path, "episode_index": episode_index},
        )
        if res.error:
            return False, res.error

        duration = res.data.get("duration_sec", 0)
        frames = res.data.get("total_frames", 0)
        fps = res.data.get("fps", 30)
        return True, f"Playing episode {episode_index}: {frames} frames @ {fps}fps ({duration:.1f}s)"

    def stop_playback(self) -> tuple[bool, str]:
        """Stop the current playback.

        Returns:
            Tuple of (success, message)
        """
        if not self._settings_client:
            return False, "Session not running"

        res = self._settings_client.send_command(SimSettingsCommand.STOP_PLAYBACK)
        if res.error:
            return False, res.error

        return True, "Playback stopped"

    def get_playback_status(self) -> dict:
        """Get the current playback status.

        Returns:
            Dict with playback status info
        """
        if not self._settings_client:
            return {"error": "Session not running", "is_playing": False}

        res = self._settings_client.send_command(SimSettingsCommand.GET_PLAYBACK_STATUS)
        if res.error:
            return {"error": res.error, "is_playing": False}
        return res.data


    def send_teleop_command(self, command: Command) -> tuple[bool, str]:
        """Send a high-level command to the teleop system.

        This currently sends the command to the default detector-to-operator port (8300)
        which the Operator components subscribe to for InputFrame messages.
        """
        if self._state != SessionState.RUNNING:
            return False, "Session not running"

        import numpy as np
        import zmq
        from beavr_network.schemas.fbs.teleop.IsRelative import IsRelative
        from beavr_network.schemas.message_builder import InputFrameBuilder

        context = zmq.Context.instance()
        socket = context.socket(zmq.PUB)
        # Using a small linger to avoid hanging on close
        socket.setsockopt(zmq.LINGER, 100)

        # Default detector port from beavr_configs.teleop.defaults.PORT_RANGES
        det_port = 8300
        try:
            socket.connect(f"tcp://127.0.0.1:{det_port}")

            # Build a minimal InputFrame with just the command
            builder = InputFrameBuilder()

            # Determine which sides to send to based on session config
            if self._current_config:
                sides = []
                if self._current_config.laterality in (HandSide.right, HandSide.bimanual):
                    sides.append(HandSide.right)
                if self._current_config.laterality in (HandSide.left, HandSide.bimanual):
                    sides.append(HandSide.left)
            else:
                # Fallback to both if config not available
                sides = [HandSide.right, HandSide.left]

            for side in sides:
                # Topic naming convention: {definitions.INPUT_FRAME}_{side.name}
                topic = f"input_frame_{side.name}"

                # Build a command-only InputFrame.
                # Operators (e.g. ArmOperator) consume high-level commands via the
                # InputFrame stream to ensure synchronization with the control loop.
                # These zeros satisfy the FlatBuffer schema requirement for vectors.
                # Schema expects flattened 1D arrays:
                # - coordinate_frame: 12 elements (3x4 transformation)
                # - keypoints: 78 elements (26 keypoints * 3 coordinates)
                input_frame = builder.build_input_frame(
                    hand_side=side,
                    command=command,
                    coordinate_frame=np.zeros((12,), dtype=np.float32),
                    keypoints=np.zeros((78,), dtype=np.float32),
                    is_relative=IsRelative.absolute,
                )

                socket.send_string(topic, zmq.SNDMORE)
                socket.send(input_frame)

            logger.info(f"📤 Sent {command.name} command to {', '.join(s.name for s in sides)} teleop")
            return True, f"Sent {command.name} to teleop"

        except Exception as e:
            logger.error(f"Failed to send teleop command: {e}")
            return False, str(e)
        finally:
            socket.close()
