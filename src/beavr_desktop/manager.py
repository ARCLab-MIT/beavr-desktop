import logging
import os
import signal
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


class BeavrManager:
    """Orchestrator for all Beavr components (Sim, Teleop, etc)."""

    def __init__(self, config_package: str = "beavr_configs"):
        """Initialize the BEAVR manager.

        Args:
            config_package: Name of the config package to use for finding robot configs.
        """
        self.config_package = config_package
        self.active_processes = {}

    def list_robots(self) -> list[str]:
        """List all available robot configurations from beavr-configs."""
        try:
            # Try to find the robot config directory in the installed package
            config_module = f"{self.config_package}.robot.entities"
            try:
                import importlib.util

                spec = importlib.util.find_spec(config_module)
                if spec and spec.origin:
                    config_dir = Path(spec.origin).parent
                else:
                    logger.error(f"Could not find module {config_module}")
                    return []
            except (ImportError, ModuleNotFoundError):
                logger.error(f"Config module {config_module} not found")
                return []

            if not config_dir.exists():
                logger.error(f"Config directory {config_dir} not found")
                return []

            robots = [f.stem for f in config_dir.glob("*.yaml")]
            return sorted(robots)
        except Exception as e:
            logger.error(f"Error listing robots: {e}")
            return []

    def start_teleop(self, robot_name: str, laterality: str, sim_env: bool):
        """Start a teleoperation session."""
        key = f"teleop_{robot_name}"
        if key in self.active_processes:
            return False, "Teleop already active"

        cmd = [
            "python3",
            "-m",
            "beavr_teleop.teleop.main",
            f"--robot_name={robot_name}",
            f"--laterality={laterality}",
            f"--sim_env={sim_env}",
        ]

        return self._launch(key, cmd)

    def start_sim(self, robot_name: str):
        """Start a simulation session."""
        key = f"sim_{robot_name}"
        if key in self.active_processes:
            return False, "Simulation already active"

        cmd = [
            "python3",
            "-m",
            "beavr_sim.main",
            f"--robot={robot_name}",
        ]

        return self._launch(key, cmd)

    def _launch(self, key: str, cmd: list[str]):
        logger.info(f"Launching {key}: {' '.join(cmd)}")
        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                preexec_fn=os.setsid,
            )
            self.active_processes[key] = process
            return True, f"{key} started"
        except Exception as e:
            return False, str(e)

    def stop_session(self, key: str):
        if key not in self.active_processes:
            return False, "Session not found"

        process = self.active_processes[key]
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            process.wait(timeout=5)
        except Exception:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)

        del self.active_processes[key]
        return True, "Stopped"

    def get_status(self, key: str):
        if key not in self.active_processes:
            return "IDLE"
        process = self.active_processes[key]
        if process.poll() is None:
            return "RUNNING"
        del self.active_processes[key]
        return "EXITED"
