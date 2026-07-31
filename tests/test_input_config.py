from beavr_configs.teleop.schemas import FingerCurlCorrectionConfig

from beavr_desktop.ui.sidebar.input_config import (
    _finger_curl_correction_config,
    _kalman_enabled_for_remote_mode,
)


def test_finger_curl_correction_config_is_none_when_disabled_and_default_when_enabled():
    assert _finger_curl_correction_config(False) is None
    assert _finger_curl_correction_config(True) == FingerCurlCorrectionConfig(
        fingers=["thumb", "index", "middle", "ring"],
        weight=1.0,
        more_closed_only=True,
    )


def test_remote_mode_preserves_desktop_dropout_prediction():
    assert _kalman_enabled_for_remote_mode(False) is False
    assert _kalman_enabled_for_remote_mode(True) is True
