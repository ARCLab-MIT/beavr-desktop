import time

import numpy as np
from beavr_configs.core.enums import ControlMode, HandSide
from beavr_configs.robots import load_robot_config

from beavr_desktop.session.hardware_dataset import (
    HardwareCameraSource,
    HardwareDatasetRecorder,
    _infer_signal_dim,
    _message_to_array,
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
    def __init__(self):
        self._frame = np.zeros((4, 5, 3), dtype=np.uint8)

    def async_read(self, timeout_ms=50):
        return self._frame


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

    def add_frame(self, state, action, images):
        self.frames.append((state, action, images))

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
    state, action, images = fake_recorder.frames[0]
    assert state.shape == (7,)
    assert action.shape == (7,)
    assert images["front"].shape == (4, 5, 3)
    assert fake_recorder.finalized
    assert all(subscriber.stopped for subscriber in subscribers)
