import time

import numpy as np
from beavr_configs.core.enums import ControlMode, HandSide
from beavr_configs.robots import load_robot_config

from beavr_desktop.session.hardware_dataset import (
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
    def __init__(self, *, depth=None):
        self._frame = np.zeros((4, 5, 3), dtype=np.uint8)
        self._depth = depth

    def async_read(self, timeout_ms=50):
        return self._frame

    def read_depth(self, timeout_ms=50):
        return self._depth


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
    assert fake_recorder.frames
    state, action, images, extras = fake_recorder.frames[0]
    assert state.shape == (7,)
    assert action.shape == (7,)
    assert images["front"].shape == (4, 5, 3)
    assert extras == {}
    assert fake_recorder.finalized
    assert all(subscriber.stopped for subscriber in subscribers)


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
