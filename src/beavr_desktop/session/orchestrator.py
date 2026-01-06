"""Session orchestration for BEAVR teleop.

Coordinates startup/shutdown of sim server, teleop client, and their communication.
"""

import logging
from dataclasses import dataclass, field
from enum import Enum

from beavr_configs.desktop.schemas import SessionConfig
from beavr_configs.shared.enums import HAND_SIDE_STR
from beavr_configs.sim.protocol import DiscoveryCommand, SceneId
from beavr_configs.sim.schemas import ComposedRobot, SimServerConfig
from beavr_configs.teleop.schemas import TeleopClientConfig
from beavr_network.network.utils import wait_for_server_ready
from beavr_network.schemas.fbs.teleop.HandSide import HandSide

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
        return HAND_SIDE_STR[self.laterality]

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
        laterality_str = HAND_SIDE_STR[laterality]

        try:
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

            self._state = SessionState.RUNNING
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

    def get_session_info(self) -> SessionInfo | None:
        """Get information about the current session."""
        return self._current_info
