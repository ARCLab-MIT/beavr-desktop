import json

from beavr_desktop.session.datasets.finalization import (
    DatasetFinalizationState,
    DatasetFinalizationStatus,
    finalization_status_path,
    read_finalization_status,
    write_finalization_status,
)


def test_finalization_status_path_uses_meta_dir(tmp_path):
    dataset_dir = tmp_path / "teleop_data"

    assert finalization_status_path(dataset_dir) == dataset_dir / "meta" / "beavr_finalization_status.json"


def test_write_and_read_finalization_status(tmp_path):
    dataset_dir = tmp_path / "teleop_data"
    status = DatasetFinalizationStatus(
        state=DatasetFinalizationState.FINALIZING,
        dataset_dir=str(dataset_dir),
        captured_frames=42,
        finalized_frames=0,
        message="Draining writer queue",
        last_error=None,
    )

    write_finalization_status(dataset_dir, status)

    raw = json.loads(finalization_status_path(dataset_dir).read_text())
    assert raw["state"] == "finalizing"
    assert raw["captured_frames"] == 42
    assert raw["message"] == "Draining writer queue"
    loaded = read_finalization_status(dataset_dir)
    assert loaded.state == DatasetFinalizationState.FINALIZING
    assert loaded.dataset_dir == str(dataset_dir)
    assert loaded.captured_frames == 42
    assert loaded.finalized_frames == 0
    assert loaded.message == "Draining writer queue"
    assert loaded.last_error is None
    assert loaded.updated_at > 0


def test_read_missing_finalization_status_returns_idle(tmp_path):
    dataset_dir = tmp_path / "teleop_data"

    status = read_finalization_status(dataset_dir)

    assert status.state == DatasetFinalizationState.IDLE
    assert status.dataset_dir == str(dataset_dir)
    assert status.captured_frames == 0
    assert status.finalized_frames == 0
    assert status.last_error is None


def test_detects_incomplete_dataset_with_staged_images_and_zero_frames(tmp_path):
    dataset_dir = tmp_path / "teleop_data"
    image_dir = dataset_dir / "images" / "observation.images.front" / "episode-000000"
    image_dir.mkdir(parents=True)
    (image_dir / "frame-000000.png").write_bytes(b"not-a-real-png")
    meta_dir = dataset_dir / "meta"
    meta_dir.mkdir()
    (meta_dir / "info.json").write_text('{"total_frames": 0, "total_episodes": 0}')

    status = read_finalization_status(dataset_dir)

    assert status.state == DatasetFinalizationState.FAILED
    assert status.captured_frames == 1
    assert status.last_error == "Dataset has staged image frames but no finalized LeRobot frames"
