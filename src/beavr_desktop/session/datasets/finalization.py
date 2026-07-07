from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path


class DatasetFinalizationState(str, Enum):
    IDLE = "idle"
    RECORDING = "recording"
    FINALIZING = "finalizing"
    COMPLETE = "complete"
    FAILED = "failed"


@dataclass(frozen=True)
class DatasetFinalizationStatus:
    state: DatasetFinalizationState
    dataset_dir: str
    captured_frames: int = 0
    finalized_frames: int = 0
    message: str | None = None
    last_error: str | None = None
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["state"] = self.state.value
        payload["updated_at"] = self.updated_at or time.time()
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, object], *, dataset_dir: str) -> DatasetFinalizationStatus:
        state_value = str(payload.get("state", DatasetFinalizationState.IDLE.value))
        try:
            state = DatasetFinalizationState(state_value)
        except ValueError:
            state = DatasetFinalizationState.FAILED
        return cls(
            state=state,
            dataset_dir=str(payload.get("dataset_dir") or dataset_dir),
            captured_frames=int(payload.get("captured_frames") or 0),
            finalized_frames=int(payload.get("finalized_frames") or 0),
            message=str(payload["message"]) if payload.get("message") is not None else None,
            last_error=str(payload["last_error"]) if payload.get("last_error") is not None else None,
            updated_at=float(payload.get("updated_at") or 0.0),
        )


def finalization_status_path(dataset_dir: str | Path) -> Path:
    return Path(dataset_dir) / "meta" / "beavr_finalization_status.json"


def write_finalization_status(dataset_dir: str | Path, status: DatasetFinalizationStatus) -> None:
    path = finalization_status_path(dataset_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(status.to_dict(), indent=2, sort_keys=True) + "\n")
    os.replace(tmp_path, path)


def read_finalization_status(dataset_dir: str | Path) -> DatasetFinalizationStatus:
    dataset_path = Path(dataset_dir)
    path = finalization_status_path(dataset_dir)
    if not path.exists():
        staged_images = _count_staged_images(dataset_path)
        finalized_frames = _finalized_frame_count(dataset_path)
        if staged_images > 0 and finalized_frames == 0:
            return DatasetFinalizationStatus(
                state=DatasetFinalizationState.FAILED,
                dataset_dir=str(dataset_path),
                captured_frames=staged_images,
                finalized_frames=0,
                last_error="Dataset has staged image frames but no finalized LeRobot frames",
            )
        return DatasetFinalizationStatus(
            state=DatasetFinalizationState.IDLE,
            dataset_dir=str(dataset_path),
            finalized_frames=finalized_frames,
        )
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        return DatasetFinalizationStatus(
            state=DatasetFinalizationState.FAILED,
            dataset_dir=str(Path(dataset_dir)),
            last_error=f"{type(exc).__name__}: {exc}",
        )
    if not isinstance(payload, dict):
        return DatasetFinalizationStatus(
            state=DatasetFinalizationState.FAILED,
            dataset_dir=str(Path(dataset_dir)),
            last_error="Finalization status manifest is not a JSON object",
        )
    return DatasetFinalizationStatus.from_dict(payload, dataset_dir=str(Path(dataset_dir)))


def _count_staged_images(dataset_dir: Path) -> int:
    images_dir = dataset_dir / "images"
    if not images_dir.exists():
        return 0
    return sum(1 for _ in images_dir.rglob("frame-*.png"))


def _finalized_frame_count(dataset_dir: Path) -> int:
    info_path = dataset_dir / "meta" / "info.json"
    if not info_path.exists():
        return 0
    try:
        payload = json.loads(info_path.read_text())
    except (OSError, json.JSONDecodeError):
        return 0
    if not isinstance(payload, dict):
        return 0
    return int(payload.get("total_frames") or 0)
