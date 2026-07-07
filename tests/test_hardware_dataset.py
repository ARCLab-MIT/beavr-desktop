import time
from types import SimpleNamespace

import numpy as np
from beavr_configs.core.enums import ControlMode, HandSide
from beavr_configs.robots import load_robot_config
from beavr_configs.teleop.definitions import ROBOT_DIAGNOSTICS
from beavr_configs.teleop.diagnostics import RobotCommandStatus

from beavr_desktop.session.datasets.hardware_recorder import (
    HardwareCameraSource,
    HardwareDatasetRecorder,
    _infer_signal_dim,
    _message_to_array,
    depth_to_heatmap_rgb,
    make_camera_feature_name,
)


class _FakeJointState:
    def __init__(self, values):
        self._values = np.asarray(values, dtype=np.float32)


def _joint_positions_rad_as_numpy(self):
    return self._values


_FakeJointState.JointPositionsRadAsNumpy = _joint_positions_rad_as_numpy


class _FakeSubscriber:
    def __init__(self, message):
        self._message = message
        self.stopped = False

    def receive(self):
        return self._message

    def stop(self):
        self.stopped = True


class _FakeCamera:
    def __init__(
        self,
        *,
        depth=None,
        confidence=None,
        advance_frames=True,
        fail_on_read_depth=False,
        missing_after=None,
    ):
        self._frame = np.zeros((4, 5, 3), dtype=np.uint8)
        self._depth = depth
        self._confidence = confidence
        self._advance_frames = advance_frames
        self._fail_on_read_depth = fail_on_read_depth
        self._missing_after = missing_after
        self._frame_data_calls = 0
        self._frame_id = 0
        self._timestamp_ns = time.monotonic_ns()
        self.read_depth_calls = 0

    def async_read(self, timeout_ms=50):
        self._advance()
        return self._frame

    def get_frame_data(self, timeout_ms=50):
        if self._missing_after is not None and self._frame_data_calls >= self._missing_after:
            return None
        self._frame_data_calls += 1
        self._advance()
        extras = {}
        if self._depth is not None:
            extras["depth"] = self._depth
        if self._confidence is not None:
            extras["confidence"] = self._confidence
        return SimpleNamespace(
            image=self._frame,
            timestamp_ns=self._timestamp_ns,
            frame_id=self._frame_id,
            extras=extras or None,
        )

    def read_depth(self, timeout_ms=50):
        self.read_depth_calls += 1
        if self._fail_on_read_depth:
            raise AssertionError("read_depth() should not be called by the recorder hot path")
        return self._depth

    def _advance(self):
        if self._advance_frames:
            self._frame_id += 1
            self._timestamp_ns = time.monotonic_ns()


class _FakeCalibrationCamera(_FakeCamera):
    def get_calibration_metadata(self):
        return {
            "source": "realsense_sdk",
            "calibration_status": "ok",
            "intrinsics": {
                "width": 5,
                "height": 4,
                "fx": 3.0,
                "fy": 4.0,
                "ppx": 2.0,
                "ppy": 1.5,
                "model": "brown_conrady",
                "coeffs": [0.0, 0.0, 0.0, 0.0, 0.0],
                "camera_matrix": [[3.0, 0.0, 2.0], [0.0, 4.0, 1.5], [0.0, 0.0, 1.0]],
            },
            "depth": None,
        }


class _FakeRecorder:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.frames = []
        self.finalized = False
        _FakeRecorder.instances.append(self)

    @property
    def queue_size(self):
        return 0

    def start_episode(self, episode_id):
        self.episode_id = episode_id

    def add_frame(self, state, action, images, extras=None):
        self.frames.append((state, action, images, extras or {}))

    def finalize(self):
        self.finalized = True


class _BlockingFinalizeRecorder(_FakeRecorder):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.finalize_started = False
        self.release_finalize = False

    def finalize(self):
        self.finalize_started = True
        deadline = time.monotonic() + 1.0
        while not self.release_finalize and time.monotonic() < deadline:
            time.sleep(0.01)
        self.finalized = True


def test_make_camera_feature_name_is_lerobot_safe():
    assert make_camera_feature_name("Anker PowerConf C200 /dev/video6") == "anker_powerconf_c200_dev_video6"
    assert make_camera_feature_name("123") == "camera_123"


def test_hardware_signal_dims_infer_common_hardware_configs():
    assert _infer_signal_dim(load_robot_config("arm_xarm7"), ControlMode.joint) == 7
    assert _infer_signal_dim(load_robot_config("gripper_xarm7"), ControlMode.joint) == 1
    assert _infer_signal_dim(load_robot_config("hand_leap"), ControlMode.joint) == 16


def test_message_to_array_reads_joint_state():
    values = np.arange(7, dtype=np.float32)
    assert np.array_equal(_message_to_array(_FakeJointState(values)), values)


def test_hardware_dataset_recorder_samples_robot_signals_and_cameras():
    _FakeRecorder.instances.clear()
    subscribers = []

    def subscriber_factory(host, port, topic, *, serializer):
        message = _FakeJointState(np.full(7, float(port), dtype=np.float32))
        subscriber = _FakeSubscriber(message)
        subscribers.append(subscriber)
        return subscriber

    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(),
                image_size=(4, 5),
            )
        ],
        fps=100,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    assert fake_recorder.kwargs["state_dim"] == 7
    assert fake_recorder.kwargs["action_dim"] == 7
    assert fake_recorder.kwargs["camera_names"] == ["front"]
    assert fake_recorder.kwargs["image_size"] == (4, 5)
    assert fake_recorder.kwargs["drop_when_full"] is False
    assert fake_recorder.kwargs["copy_on_add"] is False
    assert fake_recorder.kwargs["max_queue_size"] >= 300
    assert fake_recorder.frames
    state, action, images, extras = fake_recorder.frames[0]
    assert state.shape == (7,)
    assert action.shape == (7,)
    assert images["front"].shape == (4, 5, 3)
    assert np.array_equal(extras["observation.teleop.motion_valid"], np.ones(1, dtype=np.uint8))
    assert np.array_equal(extras["observation.teleop.xarm_error_code"], np.zeros(1, dtype=np.int32))
    assert np.array_equal(extras["observation.teleop.rebase_event"], np.zeros(1, dtype=np.uint8))
    assert fake_recorder.finalized
    assert all(subscriber.stopped for subscriber in subscribers)


def test_hardware_dataset_recorder_can_finalize_asynchronously(tmp_path):
    _FakeRecorder.instances.clear()
    blocking_recorder = None

    def recorder_factory(**kwargs):
        nonlocal blocking_recorder
        blocking_recorder = _BlockingFinalizeRecorder(**kwargs)
        return blocking_recorder

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    recorder = HardwareDatasetRecorder(
        dataset_dir=tmp_path / "async-finalize-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(),
                image_size=(4, 5),
            )
        ],
        fps=100,
        recorder_factory=recorder_factory,
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)

    started = time.monotonic()
    recorder.stop(finalize_async=True)
    elapsed = time.monotonic() - started

    assert elapsed < 0.5
    assert recorder.status()["active"] is False
    assert recorder.status()["finalization_state"] == "finalizing"
    assert blocking_recorder is not None
    assert blocking_recorder.finalize_started

    blocking_recorder.release_finalize = True
    recorder.wait_for_finalization(timeout=2.0)

    assert recorder.status()["finalization_state"] == "complete"
    assert blocking_recorder.finalized


def test_hardware_dataset_status_reports_finalization_fields(tmp_path):
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    recorder = HardwareDatasetRecorder(
        dataset_dir=tmp_path / "status-finalization-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(),
                image_size=(4, 5),
            )
        ],
        fps=100,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    status = recorder.status()
    recorder.stop()

    assert status["finalization_state"] == "recording"
    assert status["finalization_active"] is False
    assert status["finalization_last_error"] is None
    assert "finalized_frame_count" in status


def test_hardware_dataset_recorder_passes_camera_calibration_metadata():
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-camera-metadata-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front Camera",
                camera=_FakeCalibrationCamera(),
                image_size=(4, 5),
                stream_id="front-stream",
                camera_type="realsense",
                device="123456",
                fps=30,
                calibration_metadata={
                    "source": "realsense_sdk",
                    "calibration_status": "ok",
                    "intrinsics": {"fx": 3.0},
                    "depth": None,
                },
            ),
            HardwareCameraSource(
                name="side",
                label="Side Camera",
                camera=_FakeCamera(),
                image_size=(4, 5),
                stream_id="side-stream",
                camera_type="opencv",
                device="/dev/video6",
                fps=30,
            ),
        ],
        fps=100,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    recorder.stop()

    metadata = _FakeRecorder.instances[-1].kwargs["metadata"]
    hardware_cameras = metadata["beavr"]["hardware_cameras"]
    assert hardware_cameras["version"] == 1
    assert "extrinsics_note" not in hardware_cameras
    assert [camera["feature_name"] for camera in hardware_cameras["cameras"]] == ["front", "side"]

    front = hardware_cameras["cameras"][0]
    assert front["label"] == "Front Camera"
    assert front["stream_id"] == "front-stream"
    assert front["camera_type"] == "realsense"
    assert front["device"] == "123456"
    assert front["image_size"] == {"height": 4, "width": 5}
    assert front["fps"] == 30
    assert front["source"] == "realsense_sdk"
    assert front["intrinsics"] == {"fx": 3.0}
    assert "internal_extrinsics" not in front
    assert "physical_extrinsics" not in front
    assert "physical_extrinsics_status" not in front

    side = hardware_cameras["cameras"][1]
    assert side["source"] == "calibration_required"
    assert side["intrinsics"] is None
    assert "internal_extrinsics" not in side
    assert "physical_extrinsics" not in side
    assert "physical_extrinsics_status" not in side

    _, _, _, extras = _FakeRecorder.instances[-1].frames[0]
    assert "beavr" not in extras


def test_hardware_dataset_recorder_writes_motion_diagnostics():
    _FakeRecorder.instances.clear()

    fault_status = RobotCommandStatus(
        ok=False,
        faulted=True,
        status_code=1,
        xarm_error_code=31,
        xarm_warn_code=0,
        mode=0,
        state=4,
        message="collision current",
        rebase_event=True,
    )

    def subscriber_factory(host, port, topic, *, serializer):
        if topic == ROBOT_DIAGNOSTICS:
            return _FakeSubscriber(fault_status.to_json_bytes())
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-diagnostics-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(),
                image_size=(4, 5),
            )
        ],
        fps=100,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    extra_features = fake_recorder.kwargs["extra_features"]
    assert extra_features["observation.teleop.motion_valid"]["dtype"] == "uint8"
    assert extra_features["observation.teleop.xarm_error_code"]["dtype"] == "int32"
    assert extra_features["observation.teleop.sample_time_s"]["dtype"] == "float32"
    assert extra_features["observation.teleop.loop_duration_ms"]["dtype"] == "float32"
    assert extra_features["observation.teleop.timing_valid"]["dtype"] == "uint8"
    assert extra_features["observation.teleop.camera_age_ms"]["shape"] == (1,)
    assert extra_features["observation.teleop.camera_reused"]["dtype"] == "uint8"
    _, _, _, extras = fake_recorder.frames[0]
    assert np.array_equal(extras["observation.teleop.motion_valid"], np.array([0], dtype=np.uint8))
    assert np.array_equal(extras["observation.teleop.xarm_error_code"], np.array([31], dtype=np.int32))
    assert np.array_equal(extras["observation.teleop.rebase_event"], np.array([1], dtype=np.uint8))
    assert extras["observation.teleop.sample_time_s"].shape == (1,)
    assert extras["observation.teleop.loop_duration_ms"].shape == (1,)
    assert extras["observation.teleop.camera_age_ms"].shape == (1,)
    assert extras["observation.teleop.camera_reused"].shape == (1,)
    assert extras["observation.teleop.timing_valid"].shape == (1,)


def test_hardware_dataset_recorder_adds_raw_depth_extra_feature():
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    depth = np.arange(20, dtype=np.uint16).reshape(4, 5)
    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-depth-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(depth=depth),
                image_size=(4, 5),
                record_depth=True,
                depth_name="front",
                depth_size=(4, 5),
                depth_metadata={"depth.source": "realsense_sdk", "depth.format": "z16"},
            )
        ],
        fps=100,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    extra_features = fake_recorder.kwargs["extra_features"]
    assert extra_features["observation.depths.front"]["dtype"] == "uint16"
    assert extra_features["observation.depths.front"]["shape"] == (4, 5)
    assert extra_features["observation.depths.front"]["info"]["depth.source"] == "realsense_sdk"
    _, _, _, extras = fake_recorder.frames[0]
    assert np.array_equal(extras["observation.depths.front"], depth)


def test_hardware_dataset_recorder_adds_confidence_extra_feature_when_requested():
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    depth = np.arange(20, dtype=np.uint16).reshape(4, 5)
    confidence = np.where(depth > 0, 255, 0).astype(np.uint8)
    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-confidence-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(depth=depth, confidence=confidence),
                image_size=(4, 5),
                record_depth=True,
                record_confidence=True,
                depth_name="front",
                depth_size=(4, 5),
            )
        ],
        fps=100,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    extra_features = fake_recorder.kwargs["extra_features"]
    assert extra_features["observation.confidence.front"]["dtype"] == "uint8"
    assert extra_features["observation.confidence.front"]["shape"] == (4, 5)
    _, _, _, extras = fake_recorder.frames[0]
    assert np.array_equal(extras["observation.confidence.front"], confidence)


def test_hardware_dataset_recorder_adds_depth_heatmap_video_when_enabled():
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    depth = np.arange(20, dtype=np.uint16).reshape(4, 5)
    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-depth-video-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(depth=depth),
                image_size=(4, 5),
                record_depth=True,
                depth_name="front",
                depth_size=(4, 5),
                record_depth_video=True,
                depth_video_name="front.depth_heatmap",
            )
        ],
        fps=100,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    assert fake_recorder.kwargs["camera_names"] == ["front", "front.depth_heatmap"]
    _, _, images, extras = fake_recorder.frames[0]
    assert images["front.depth_heatmap"].shape == (4, 5, 3)
    assert images["front.depth_heatmap"].dtype == np.uint8
    assert np.count_nonzero(images["front.depth_heatmap"]) > 0
    assert np.array_equal(extras["observation.depths.front"], depth)


def test_hardware_dataset_recorder_reuses_latest_camera_frame_at_target_rate():
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-timebase-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(advance_frames=False),
                image_size=(4, 5),
            )
        ],
        fps=30,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    time.sleep(0.18)
    status = recorder.status()
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    assert status["target_fps"] == 30
    assert len(fake_recorder.frames) >= 3
    reused_values = [int(frame[3]["observation.teleop.camera_reused"][0]) for frame in fake_recorder.frames]
    assert any(value == 1 for value in reused_values)


def test_hardware_dataset_recorder_reuses_cache_when_camera_has_no_new_snapshot():
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-cached-camera-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=_FakeCamera(missing_after=1),
                image_size=(4, 5),
            )
        ],
        fps=30,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    time.sleep(0.12)
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    assert len(fake_recorder.frames) >= 2
    assert all(int(frame[3]["observation.teleop.camera_reused"][0]) == 1 for frame in fake_recorder.frames)


def test_hardware_dataset_recorder_depth_uses_latest_frame_bundle_not_blocking_read():
    _FakeRecorder.instances.clear()

    def subscriber_factory(host, port, topic, *, serializer):
        return _FakeSubscriber(_FakeJointState(np.full(7, float(port), dtype=np.float32)))

    depth = np.arange(20, dtype=np.uint16).reshape(4, 5)
    camera = _FakeCamera(depth=depth, fail_on_read_depth=True)
    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-depth-bundle-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=camera,
                image_size=(4, 5),
                record_depth=True,
                depth_name="front",
                depth_size=(4, 5),
            )
        ],
        fps=30,
        recorder_factory=lambda **kwargs: _FakeRecorder(**kwargs),
        subscriber_factory=subscriber_factory,
        teleop_host="127.0.0.1",
        input_device="vr",
    )

    recorder.start()
    deadline = time.monotonic() + 1.0
    while recorder.status()["frame_count"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    recorder.stop()

    fake_recorder = _FakeRecorder.instances[-1]
    assert camera.read_depth_calls == 0
    _, _, _, extras = fake_recorder.frames[0]
    assert np.array_equal(extras["observation.depths.front"], depth)


def test_depth_to_heatmap_rgb_marks_invalid_depth_black():
    heatmap = depth_to_heatmap_rgb(
        np.array(
            [
                [0, 100, 200],
                [300, np.iinfo(np.uint16).max, 400],
            ],
            dtype=np.uint16,
        )
    )

    assert heatmap.shape == (2, 3, 3)
    assert heatmap.dtype == np.uint8
    assert np.array_equal(heatmap[0, 0], np.zeros(3, dtype=np.uint8))
    assert np.array_equal(heatmap[1, 1], np.zeros(3, dtype=np.uint8))
    assert np.count_nonzero(heatmap) > 0


def test_hardware_dataset_recorder_rejects_depth_source_without_reader():
    recorder = HardwareDatasetRecorder(
        dataset_dir="/tmp/beavr-test-hardware-depth-dataset",
        robot_names=["arm_xarm7"],
        laterality=HandSide.right,
        camera_sources=[
            HardwareCameraSource(
                name="front",
                label="Front",
                camera=object(),
                image_size=(4, 5),
                record_depth=True,
            )
        ],
    )

    try:
        recorder._collect_extra_features()
    except RuntimeError as exc:
        assert "has no read_depth" in str(exc)
    else:
        raise AssertionError("Expected missing read_depth() to fail")
