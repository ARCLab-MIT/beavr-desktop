from __future__ import annotations

import atexit
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import weakref
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from beavr_configs.network.discovery import SimDiscovery

import draccus
from beavr_configs.core.enums import InputDevice
from beavr_configs.sim.protocol import SceneId
from beavr_configs.sim.schemas import SimServerConfig
from beavr_configs.teleop.schemas import TeleopClientConfig

logger = logging.getLogger(__name__)

# Session file for persistence across web server restarts
SESSION_FILE = Path("/tmp/beavr_session.json")

# Module-level registry for cleanup on exit
_active_managers: weakref.WeakSet[ProcessManager] = weakref.WeakSet()


"""Process management for BEAVR components.

Handles launching, monitoring, and stopping external processes (sim server, teleop client).
CRITICAL: This manager must NEVER leave zombie processes running.
"""


class AdoptedProcess:
    """Wrapper for processes adopted by PID (no Popen handle available).

    Provides a minimal interface compatible with subprocess.Popen for tracking.
    """

    def __init__(self, pid: int):
        self._pid = pid

    @property
    def pid(self) -> int:
        return self._pid

    def poll(self) -> int | None:
        """Check if process is still running. Returns None if running, else exit code."""
        try:
            os.kill(self._pid, 0)
            return None  # Process is running
        except ProcessLookupError:
            return -1  # Process has exited
        except PermissionError:
            return None  # Process exists but we can't signal it


def _cleanup_all_on_exit() -> None:
    """Cleanup handler registered with atexit - kills ALL processes from all managers."""
    for manager in list(_active_managers):
        try:
            manager.stop_all(force=True)
        except Exception as e:
            logger.error(f"Error during atexit cleanup: {e}")


# Register once at module load
atexit.register(_cleanup_all_on_exit)


class ProcessManager:
    """Manages subprocess lifecycle for BEAVR components.

    Provides methods to start/stop sim servers and teleop clients,
    track their status, and clean up on shutdown.

    GUARANTEES:
    - All processes are killed on stop_all() or object destruction
    - atexit handler ensures cleanup even on crashes
    - Uses process groups for reliable child process cleanup
    """

    # Track all instances for global cleanup
    _instances: ClassVar[weakref.WeakSet[ProcessManager]] = weakref.WeakSet()

    def __init__(self):
        """Initialize the process manager."""
        self._processes: dict[str, subprocess.Popen] = {}
        self._log_files: dict[str, Any] = {}  # Keep file handles alive
        self._teleop_session = None  # TeleopSession populated on start_teleop

        # Register this instance for cleanup
        _active_managers.add(self)
        ProcessManager._instances.add(self)

        # Also handle SIGTERM/SIGINT for graceful shutdown
        self._original_sigterm = signal.getsignal(signal.SIGTERM)
        self._original_sigint = signal.getsignal(signal.SIGINT)
        try:
            signal.signal(signal.SIGTERM, self._signal_handler)
            signal.signal(signal.SIGINT, self._signal_handler)
        except ValueError:
            # This happens when running in a non-main thread (e.g. Streamlit's script runner)
            # We'll rely on atexit cleanup in this case
            logger.warning(
                "Could not register signal handlers (not in main thread). "
                "Reliable cleanup will depend on atexit hooks."
            )

    def __del__(self):
        """Destructor - ensure all processes are killed."""
        try:
            self.stop_all(force=True)
        except Exception:
            pass

    def _signal_handler(self, signum, frame):
        """Handle termination signals by cleaning up processes."""
        logger.info(f"Received signal {signum}, cleaning up processes...")
        self.stop_all(force=True)

        # Call original handler
        if signum == signal.SIGTERM and callable(self._original_sigterm):
            self._original_sigterm(signum, frame)
        elif signum == signal.SIGINT and callable(self._original_sigint):
            self._original_sigint(signum, frame)
        else:
            sys.exit(128 + signum)

    def is_running(self, key: str) -> bool:
        """Check if a process is currently running.

        Args:
            key: Process identifier (e.g., "sim", "teleop")

        Returns:
            True if process exists and is running
        """
        if key not in self._processes:
            return False

        process = self._processes[key]
        if process.poll() is None:
            return True

        # Process exited, clean up
        del self._processes[key]
        return False

    def start_sim(
        self,
        scene: SceneId,
        config: SimServerConfig | None = None,
    ) -> tuple[bool, str]:
        """Start the simulation server.

        Args:
            scene: Scene ID (from beavr-sim SceneId enum)
            config: Optional server configuration

        Returns:
            Tuple of (success, message)
        """
        key = "sim"
        if self.is_running(key):
            return False, "Simulation already running"

        config = config or SimServerConfig()
        config.scene = scene.value

        # Write config to temp file
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False, prefix="beavr_sim_cfg_"
        ) as f:
            json.dump(draccus.encode(config), f, indent=2)
            config_path = f.name

        logger.info(f"📝 Wrote sim config to {config_path}")

        # Build command with config path
        cmd = [
            sys.executable,  # Use same Python as current process
            "-u",  # Unbuffered output so logs appear immediately
            "-m",
            "beavr_sim.main",
            f"--config_path={config_path}",
        ]

        return self._launch(key, cmd)

    def start_teleop(
        self,
        robot_names: list[str],
        laterality: str,
        config: TeleopClientConfig | None = None,
        discovery: SimDiscovery | None = None,
    ) -> tuple[bool, str]:
        """Start the teleop client.

        Args:
            robot_names: List of robot config names
            laterality: Hand laterality ("right", "left", "bimanual")
            config: Optional client configuration
            discovery: Optional simulation discovery info

        Returns:
            Tuple of (success, message)
        """
        from beavr_configs.core.enums import HandSide
        from beavr_configs.teleop.session import TeleopSession

        key = "teleop"
        if self.is_running(key):
            return False, "Teleop already running"

        config = config or TeleopClientConfig()

        # Build TeleopSession from inputs
        # Note: Disable the subprocess KeyboardBroadcaster since beavr-desktop
        # handles keyboard input via the web UI component (WebKeyboardBroadcaster)
        session = TeleopSession(
            robot_names=robot_names,
            laterality=HandSide[laterality],
            sim_env=config.sim_env,
            teleop_host=config.host_address,
            operate=config.operate,
            robot_interface=config.robot_interface,
            enable_keyboard_broadcaster=False,  # Desktop handles keyboard input
            input_device=InputDevice(config.input_device) if config.input_device else None,
            remote_mode=config.remote_mode,
            record_keypoints=config.record_keypoints,
            record_teleop_trace=config.record_teleop_trace,
            video_stream=config.video_stream,
        )

        # Build component configurations so we can inspect ports
        from beavr_teleop.teleop.configs.factory.config_factory import build_session_components

        session.components = build_session_components(session, discovery=discovery)
        self._teleop_session = session

        import json

        # Write session config to temp file (JSON handles IntEnum automatically)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False, prefix="beavr_session_"
        ) as f:
            json.dump(draccus.encode(session), f, indent=2)
            config_path = f.name

        logger.info(f"📝 Wrote session config to {config_path}")

        # Build command with config path
        cmd = [
            sys.executable,  # Use same Python as current process
            "-u",  # Unbuffered output so logs appear immediately
            "-m",
            "beavr_teleop.teleop.main",
            f"--config_path={config_path}",
        ]

        return self._launch(key, cmd)

    def _launch(self, key: str, cmd: list[str]) -> tuple[bool, str]:
        """Launch a subprocess.

        Args:
            key: Process identifier
            cmd: Command to run

        Returns:
            Tuple of (success, message)
        """
        logger.info(f"🚀 Launching {key}: {' '.join(cmd)}")

        try:
            log_file = open("/tmp/beavr_logs.txt", "a")
            log_file.write(f"\n--- Launching {key} ---\n")
            log_file.flush()

            process = subprocess.Popen(
                cmd,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
            self._processes[key] = process
            self._log_files[key] = log_file  # Keep file handle alive
            logger.info(f"✅ {key} started (PID: {process.pid})")
            return True, f"{key} started (PID: {process.pid})"

        except FileNotFoundError as e:
            msg = f"Command not found: {cmd[0]}"
            logger.error(f"❌ {msg}: {e}")
            return False, msg

        except Exception as e:
            msg = f"Failed to start {key}: {e}"
            logger.error(f"❌ {msg}")
            return False, msg

    def start_replay(
        self,
        file: str,
        side: str = "right",
        loop: bool = True,
    ) -> tuple[bool, str]:
        """Start the beavr-replay script as a subprocess.

        Args:
            file: Path to the .npz recording file
            side: Hand side to replay ("right" or "left")
            loop: Whether to loop the replay indefinitely

        Returns:
            Tuple of (success, message)
        """
        key = "replay"
        if self.is_running(key):
            return False, "Replay already running"

        cmd = [
            sys.executable,
            "-m",
            "beavr_teleop.teleop.scripts.replay_input_frames",
            "--file",
            file,
            "--side",
            side,
        ]
        if loop:
            cmd.append("--loop")

        return self._launch(key, cmd)

    def stop(self, key: str, timeout: float = 5.0) -> tuple[bool, str]:
        """Stop a running process.

        Args:
            key: Process identifier
            timeout: Seconds to wait for graceful shutdown before force kill

        Returns:
            Tuple of (success, message)
        """
        if key not in self._processes:
            return True, f"{key} not running"

        process = self._processes[key]
        pid = process.pid
        logger.info(f"🛑 Stopping {key} (PID: {pid})...")

        try:
            # Send SIGTERM to entire process group for clean shutdown
            try:
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                # Process might already be gone
                pass

            # Wait for process to exit
            # For AdoptedProcess, we poll; for Popen, we can use wait()
            if isinstance(process, AdoptedProcess):
                # Poll until exit or timeout
                import time

                start = time.time()
                while time.time() - start < timeout:
                    if process.poll() is not None:
                        logger.info(f"✅ {key} stopped gracefully")
                        break
                    time.sleep(0.1)
                else:
                    logger.warning(f"⚠️ {key} did not stop gracefully, force killing...")
                    self._force_kill(pid)
            else:
                try:
                    process.wait(timeout=timeout)
                    logger.info(f"✅ {key} stopped gracefully")
                except subprocess.TimeoutExpired:
                    # Force kill if still running
                    logger.warning(f"⚠️ {key} did not stop gracefully, force killing...")
                    self._force_kill(pid)

        except ProcessLookupError:
            # Process already gone
            logger.debug(f"{key} already exited")
        except Exception as e:
            logger.error(f"❌ Error stopping {key}: {e}")
            # Still try to force kill
            self._force_kill(pid)
            return False, str(e)
        finally:
            if key in self._processes:
                del self._processes[key]
            if key in self._log_files:
                try:
                    self._log_files[key].close()
                except Exception:
                    pass
                del self._log_files[key]

        return True, f"{key} stopped"

    def _force_kill(self, pid: int) -> None:
        """Force kill a process and its children."""
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

        # Also try direct kill
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def stop_all(self, force: bool = False) -> None:
        """Stop all managed processes.

        Args:
            force: If True, skip graceful shutdown and force kill immediately
        """
        keys = list(self._processes.keys())
        for key in keys:
            if force:
                process = self._processes.get(key)
                if process:
                    self._force_kill(process.pid)
                    if key in self._processes:
                        del self._processes[key]
            else:
                self.stop(key)

    def get_status(self, key: str) -> str:
        """Get status string for a process.

        Returns:
            "RUNNING", "IDLE", or "EXITED"
        """
        if key not in self._processes:
            return "IDLE"

        process = self._processes[key]
        if process.poll() is None:
            return "RUNNING"

        # Process exited
        del self._processes[key]
        return "EXITED"

    @property
    def teleop_session(self):
        """Get the current teleop session if it exists."""
        return self._teleop_session

    # -------------------------------------------------------------------------
    # Session File Persistence (for orphan detection/recovery)
    # -------------------------------------------------------------------------

    def save_session_file(self, config: dict) -> None:
        """Persist session info for recovery after restart.

        Args:
            config: Session configuration dict to persist
        """
        sim_pid = None
        teleop_pid = None

        if "sim" in self._processes:
            sim_pid = self._processes["sim"].pid
        if "teleop" in self._processes:
            teleop_pid = self._processes["teleop"].pid

        data = {
            "started_at": datetime.now().isoformat(),
            "sim_pid": sim_pid,
            "teleop_pid": teleop_pid,
            "config": config,
        }
        try:
            SESSION_FILE.write_text(json.dumps(data, indent=2))
            logger.debug(f"Session file saved: {SESSION_FILE}")
        except Exception as e:
            logger.warning(f"Failed to save session file: {e}")

    @staticmethod
    def clear_session_file() -> None:
        """Remove the session file."""
        try:
            if SESSION_FILE.exists():
                SESSION_FILE.unlink()
                logger.debug("Session file cleared")
        except Exception as e:
            logger.warning(f"Failed to clear session file: {e}")

    @staticmethod
    def _is_pid_alive(pid: int | None) -> bool:
        """Check if a PID is alive using os.kill(pid, 0)."""
        if pid is None:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # Process exists but we can't signal it (still counts as alive)
            return True

    @classmethod
    def detect_orphan_session(cls) -> dict | None:
        """Check if a session file exists with live processes.

        Returns:
            Session data dict if orphan found, None otherwise.
        """
        if not SESSION_FILE.exists():
            return None

        try:
            data = json.loads(SESSION_FILE.read_text())
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Corrupt session file, removing: {e}")
            cls.clear_session_file()
            return None

        sim_pid = data.get("sim_pid")
        teleop_pid = data.get("teleop_pid")

        sim_alive = cls._is_pid_alive(sim_pid)
        teleop_alive = cls._is_pid_alive(teleop_pid)

        if sim_alive or teleop_alive:
            data["sim_alive"] = sim_alive
            data["teleop_alive"] = teleop_alive
            logger.info(
                f"Orphan session detected: sim_pid={sim_pid} (alive={sim_alive}), "
                f"teleop_pid={teleop_pid} (alive={teleop_alive})"
            )
            return data

        # No live processes, clean up stale file
        logger.debug("Session file exists but processes are dead, cleaning up")
        cls.clear_session_file()
        return None

    def kill_orphan_processes(self, orphan_data: dict) -> tuple[bool, str]:
        """Kill orphan processes from a previous session.

        Args:
            orphan_data: Dict with sim_pid and teleop_pid

        Returns:
            Tuple of (success, message)
        """
        sim_pid = orphan_data.get("sim_pid")
        teleop_pid = orphan_data.get("teleop_pid")
        killed = []

        for name, pid in [("sim", sim_pid), ("teleop", teleop_pid)]:
            if pid and self._is_pid_alive(pid):
                logger.info(f"Killing orphan {name} process (PID: {pid})")
                self._force_kill(pid)
                killed.append(name)

        self.clear_session_file()

        if killed:
            return True, f"Killed orphan processes: {', '.join(killed)}"
        return True, "No orphan processes to kill"

    def adopt_processes(self, orphan_data: dict) -> bool:
        """Adopt existing processes from a previous session.

        Takes over orphan processes by storing AdoptedProcess wrappers in _processes.
        This allows stop() and is_running() to work with adopted processes.

        Args:
            orphan_data: Dict with sim_pid, teleop_pid, and config

        Returns:
            True if at least one process was adopted
        """
        sim_pid = orphan_data.get("sim_pid")
        teleop_pid = orphan_data.get("teleop_pid")
        adopted = []

        if sim_pid and self._is_pid_alive(sim_pid):
            self._processes["sim"] = AdoptedProcess(sim_pid)
            adopted.append(f"sim (PID: {sim_pid})")
            logger.info(f"Adopted sim process (PID: {sim_pid})")

        if teleop_pid and self._is_pid_alive(teleop_pid):
            self._processes["teleop"] = AdoptedProcess(teleop_pid)
            adopted.append(f"teleop (PID: {teleop_pid})")
            logger.info(f"Adopted teleop process (PID: {teleop_pid})")

        if adopted:
            logger.info(f"Adopted processes: {', '.join(adopted)}")
            return True

        logger.warning("No live processes to adopt")
        return False
