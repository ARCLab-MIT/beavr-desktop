"""BEAVR Desktop Application - GUI for controlling BEAVR robot systems."""

__version__ = "0.2.0"

from beavr_desktop.config.config import SessionConfig, SimServerConfig, TeleopClientConfig
from beavr_desktop.session.manager import ProcessManager
from beavr_desktop.session.orchestrator import SessionInfo, SessionOrchestrator, SessionState, SessionStatus
from beavr_desktop.ui.robot_selector import (
    ComposedRobot,
    SceneId,
    get_composed_robot,
    get_composed_robot_by_name,
    list_composed_robots,
    list_scenes,
)

__all__ = [
    # Config
    "SessionConfig",
    "SimServerConfig",
    "TeleopClientConfig",
    # Manager
    "ProcessManager",
    # Orchestrator
    "SessionOrchestrator",
    "SessionState",
    "SessionStatus",
    "SessionInfo",
    # Robot selection (re-exported from beavr-sim)
    "ComposedRobot",
    "SceneId",
    "list_composed_robots",
    "list_scenes",
    "get_composed_robot",
    "get_composed_robot_by_name",
]
