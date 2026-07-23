from beavr_configs.teleop.schemas import FingerCurlCorrectionConfig

from beavr_desktop.ui.sidebar.input_config import _finger_curl_correction_config


def test_finger_curl_correction_config_is_none_when_disabled_and_default_when_enabled():
    assert _finger_curl_correction_config(False) is None
    assert _finger_curl_correction_config(True) == FingerCurlCorrectionConfig()
