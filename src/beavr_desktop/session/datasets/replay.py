from __future__ import annotations

import csv
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import zmq
from beavr_configs.core.enums import ControlMode, HandSide, InputDevice
from beavr_configs.desktop.defaults import DEFAULT_DESKTOP_HOST
from beavr_configs.robots import load_robot_config
from beavr_configs.teleop.definitions import ROBOT_STATE
from beavr_configs.teleop.protocol import TeleopPortFormulas
from beavr_network.schemas.message_builder import CartesianStateBuilder, JointStateBuilder

from .hardware_recorder import _active_sides, _infer_signal_dim, _resolve_control_mode

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ReplaySignal:
    robot_id: str
    side: HandSide
    control_mode: ControlMode
    dim: int
    indices: list[int]
    port: int


class DatasetActionPlayer:
    """Replay LeRobot dataset actions into the active teleop interfaces."""

    def __init__(
        self,
        *,
        dataset_path: str | Path,
        robot_names: list[str],
        laterality: HandSide,
        teleop_host: str | None = None,
        input_device: str | InputDevice | None = None,
        episode_index: int = 0,
        trace_path: str | Path | None = None,
    ):
        self._dataset_path = Path(dataset_path)
        self._robot_names = list(robot_names)
        self._laterality = laterality
        self._teleop_host = teleop_host or DEFAULT_DESKTOP_HOST
        self._input_device = _coerce_input_device(input_device)
        self._episode_index = int(episode_index)
        self._trace_path = Path(trace_path) if trace_path else None

        self._actions: np.ndarray | None = None
        self._signals: list[_ReplaySignal] = []
        self._fps = 30
        self._current_frame = 0
        self._total_frames = 0
        self._active = False
        self._paused = False
        self._last_error: str | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()

    def start(self) -> None:
        if self._active:
            return

        self._actions, action_names = _load_episode_actions(self._dataset_path, self._episode_index)
        self._fps = _load_dataset_fps(self._dataset_path)
        self._signals = _build_replay_signals(
            robot_names=self._robot_names,
            laterality=self._laterality,
            input_device=self._input_device,
            action_names=action_names,
            action_dim=int(self._actions.shape[1]),
        )
        self._total_frames = int(self._actions.shape[0])
        self._current_frame = 0
        self._last_error = None
        self._paused = False
        self._stop_event.clear()
        self._active = True
        self._thread = threading.Thread(
            target=self._run,
            name="DatasetActionPlayer",
            daemon=True,
        )
        self._thread.start()

    def pause(self) -> None:
        with self._send_lock:
            with self._lock:
                self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            self._active = False
            self._paused = False
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            if self._thread.is_alive():
                logger.warning("Dataset replay thread did not stop cleanly")
            self._thread = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "paused": self._paused,
                "dataset_path": str(self._dataset_path),
                "episode_index": self._episode_index,
                "current_frame": self._current_frame,
                "total_frames": self._total_frames,
                "fps": self._fps,
                "progress": self._current_frame / max(1, self._total_frames),
                "last_error": self._last_error,
            }

    def _run(self) -> None:
        assert self._actions is not None
        sockets: dict[int, zmq.Socket] = {}
        ctx = zmq.Context.instance()
        joint_builder = JointStateBuilder()
        cartesian_builder = CartesianStateBuilder()
        trace_file = None
        trace_writer = None

        try:
            if self._trace_path is not None:
                self._trace_path.parent.mkdir(parents=True, exist_ok=True)
                trace_file = open(self._trace_path, "w", newline="")
                trace_writer = csv.writer(trace_file)
                trace_writer.writerow(
                    ["elapsed_s", "frame_index", "robot_id", "side", "control_mode", "values_json"]
                )

            for signal in self._signals:
                if signal.port not in sockets:
                    socket = ctx.socket(zmq.PUB)
                    socket.setsockopt(zmq.LINGER, 0)
                    socket.bind(f"tcp://*:{signal.port}")
                    sockets[signal.port] = socket

            # Let interface subscribers finish connecting to our replay publishers.
            time.sleep(0.3)
            period_s = 1.0 / max(1, self._fps)
            next_frame_at = time.monotonic()
            started_at = next_frame_at

            while not self._stop_event.is_set():
                with self._lock:
                    if not self._active:
                        break
                    paused = self._paused
                    frame_idx = self._current_frame

                if paused:
                    time.sleep(0.02)
                    next_frame_at = time.monotonic() + period_s
                    continue

                if frame_idx >= self._total_frames:
                    break

                now = time.monotonic()
                if now < next_frame_at:
                    time.sleep(min(0.02, next_frame_at - now))
                    continue

                with self._send_lock:
                    with self._lock:
                        if not self._active:
                            break
                        if self._paused:
                            next_frame_at = time.monotonic() + period_s
                            continue
                        frame_idx = self._current_frame

                    action = self._actions[frame_idx]
                    for signal in self._signals:
                        vector = np.asarray(action[signal.indices], dtype=np.float32)
                        payload = _build_state_payload(
                            signal,
                            vector,
                            joint_builder=joint_builder,
                            cartesian_builder=cartesian_builder,
                        )
                        sockets[signal.port].send_multipart([ROBOT_STATE.encode(), bytes(payload)])
                        if trace_writer is not None:
                            trace_writer.writerow(
                                [
                                    time.monotonic() - started_at,
                                    frame_idx,
                                    signal.robot_id,
                                    signal.side.name,
                                    signal.control_mode.value,
                                    json.dumps(vector.astype(float).tolist()),
                                ]
                            )

                    with self._lock:
                        self._current_frame = frame_idx + 1
                    if trace_file is not None and frame_idx % max(1, self._fps) == 0:
                        trace_file.flush()
                next_frame_at += period_s

        except Exception as exc:
            logger.exception("Dataset playback failed")
            with self._lock:
                self._last_error = str(exc)
        finally:
            if trace_file is not None:
                trace_file.close()
            for socket in sockets.values():
                socket.close()
            with self._lock:
                self._active = False
                self._paused = False


def _load_dataset_fps(dataset_path: Path) -> int:
    meta_path = dataset_path / "meta" / "info.json"
    with open(meta_path) as f:
        meta = json.load(f)
    return int(meta.get("fps", 30))


def _load_episode_actions(dataset_path: Path, episode_index: int) -> tuple[np.ndarray, list[str] | None]:
    meta_path = dataset_path / "meta" / "info.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"Dataset metadata not found: {meta_path}")
    with open(meta_path) as f:
        meta = json.load(f)

    total_episodes = int(meta.get("total_episodes", 0))
    if episode_index >= total_episodes:
        raise ValueError(f"Episode {episode_index} not found. Dataset has {total_episodes} episodes.")

    action_names = meta.get("features", {}).get("action", {}).get("names")
    data_dir = dataset_path / "data"
    frames = []
    for chunk_dir in sorted(data_dir.glob("chunk-*")):
        for parquet_file in sorted(chunk_dir.glob("*.parquet")):
            df = pd.read_parquet(parquet_file)
            episode_df = df[df["episode_index"] == episode_index]
            if len(episode_df) > 0:
                frames.append(episode_df)

    if not frames:
        raise ValueError(f"No data found for episode {episode_index}")

    episode = pd.concat(frames, ignore_index=True).sort_values("frame_index").reset_index(drop=True)
    actions = np.asarray(episode["action"].tolist(), dtype=np.float32)
    if actions.ndim != 2:
        raise ValueError(f"Expected 2D action array, got shape {actions.shape}")
    return actions, list(action_names) if action_names else None


def _build_replay_signals(
    *,
    robot_names: list[str],
    laterality: HandSide,
    input_device: InputDevice,
    action_names: list[str] | None,
    action_dim: int,
) -> list[_ReplaySignal]:
    signals: list[_ReplaySignal] = []
    fallback_offset = 0

    for robot_index, robot_name in enumerate(robot_names):
        config = load_robot_config(robot_name)
        control_mode = _resolve_control_mode(config)
        dim = _infer_signal_dim(config, control_mode)

        for side in _active_sides(laterality):
            robot_id = config.id
            if robot_id is not None:
                from dataclasses import replace

                robot_label = replace(robot_id, side=side).full_id
            else:
                robot_label = f"{robot_name}_{side.name}"

            if action_names:
                prefix = f"{robot_label}_action_"
                indices = [i for i, name in enumerate(action_names) if name.startswith(prefix)]
                if len(indices) != dim:
                    raise ValueError(
                        f"Dataset action schema has {len(indices)} values for {robot_label}, expected {dim}"
                    )
            else:
                indices = list(range(fallback_offset, fallback_offset + dim))
                fallback_offset += dim

            if max(indices, default=-1) >= action_dim:
                raise ValueError(f"Dataset action indices for {robot_label} exceed action dim {action_dim}")

            ports = TeleopPortFormulas.get_operator_port_bundle(robot_index, side, input_device)
            signals.append(
                _ReplaySignal(
                    robot_id=robot_label,
                    side=side,
                    control_mode=control_mode,
                    dim=dim,
                    indices=indices,
                    port=ports.ops_to_int_port,
                )
            )

    if not signals:
        raise ValueError("No hardware replay signals configured")
    return signals


def _build_state_payload(
    signal: _ReplaySignal,
    vector: np.ndarray,
    *,
    joint_builder: JointStateBuilder,
    cartesian_builder: CartesianStateBuilder,
) -> bytes:
    if vector.size != signal.dim:
        raise ValueError(f"{signal.robot_id} action has dim {vector.size}, expected {signal.dim}")

    if signal.control_mode == ControlMode.cartesian:
        if vector.size == 16:
            return cartesian_builder.build_cartesian_state_homo(vector.reshape(4, 4), signal.side)
        if vector.size == 7:
            return cartesian_builder.build_cartesian_state_quat(signal.side, vector[:3], vector[3:])
        raise ValueError(f"Unsupported Cartesian action dim {vector.size} for {signal.robot_id}")

    return joint_builder.build_joint_state(signal.side, joint_positions_rad=vector)


def _coerce_input_device(input_device: str | InputDevice | None) -> InputDevice:
    if isinstance(input_device, InputDevice):
        return input_device
    if input_device is None:
        return InputDevice.NONE
    try:
        return InputDevice(str(input_device))
    except ValueError:
        try:
            return InputDevice[str(input_device).upper()]
        except KeyError:
            return InputDevice.NONE
