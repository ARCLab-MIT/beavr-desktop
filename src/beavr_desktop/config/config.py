"""Centralized configuration for beavr-desktop.

All port numbers, paths, and constants are derived from beavr-configs and beavr-sim.
NEVER use loose literals - if a value is needed, add it to the appropriate source package.
"""

from dataclasses import dataclass, field

from beavr_configs import DefaultPorts
from beavr_configs.teleop.vr.network import VRNetworkConfig
from beavr_network.schemas.fbs.teleop.HandSide import HandSide
from beavr_sim.scenes import SceneId


@dataclass(frozen=True)
class SimServerConfig:
    """Configuration for launching simulation server."""

    host: str = "0.0.0.0"
    observation_port: int = int(DefaultPorts.OBSERVATION)
    action_port: int = int(DefaultPorts.ACTION)
    manifest_port: int = int(DefaultPorts.MANIFEST)
    use_viewer: bool = True
    enable_streaming: bool = False
    stream_port: int = int(DefaultPorts.VIDEO_STREAM)


@dataclass(frozen=True)
class TeleopClientConfig:
    """Configuration for launching teleop client."""

    host_address: str = "127.0.0.1"  # Connect to local sim by default
    sim_env: bool = True
    external_sim: bool = True  # Connect to external sim server instead of spawning one
    operate: bool = True
    robot_interface: bool = True


@dataclass
class SessionConfig:
    """Complete session configuration for a teleop run."""

    robot_names: list[str] = field(default_factory=list)
    scene: SceneId = SceneId.TELEOP
    laterality: HandSide = HandSide.right
    sim: SimServerConfig = field(default_factory=SimServerConfig)
    teleop: TeleopClientConfig = field(default_factory=TeleopClientConfig)
    vr: VRNetworkConfig = field(default_factory=VRNetworkConfig)

    def get_robot_name_string(self) -> str:
        """Get comma-separated robot names for CLI args."""
        return ",".join(self.robot_names)
