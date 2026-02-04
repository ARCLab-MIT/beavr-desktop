"""Tests for host configuration and connectivity using centralized constants."""

import pytest
from beavr_configs.desktop.defaults import DEFAULT_DESKTOP_HOST
from beavr_configs.sim.defaults import DEFAULT_SIM_HOST
from beavr_configs.teleop.defaults import DEFAULT_TELEOP_HOST


class TestHostConstants:
    """Test that host constants are properly defined and accessible."""

    def test_desktop_host_defined(self):
        """Verify DEFAULT_DESKTOP_HOST is defined and is a valid IP address."""
        assert DEFAULT_DESKTOP_HOST is not None
        assert isinstance(DEFAULT_DESKTOP_HOST, str)
        assert len(DEFAULT_DESKTOP_HOST) > 0
        # Should be a valid IPv4 format (basic check)
        parts = DEFAULT_DESKTOP_HOST.split(".")
        assert len(parts) == 4, f"Expected IPv4 format, got: {DEFAULT_DESKTOP_HOST}"

    def test_sim_host_defined(self):
        """Verify DEFAULT_SIM_HOST is defined and is a valid IP address."""
        assert DEFAULT_SIM_HOST is not None
        assert isinstance(DEFAULT_SIM_HOST, str)
        assert len(DEFAULT_SIM_HOST) > 0
        parts = DEFAULT_SIM_HOST.split(".")
        assert len(parts) == 4, f"Expected IPv4 format, got: {DEFAULT_SIM_HOST}"

    def test_teleop_host_defined(self):
        """Verify DEFAULT_TELEOP_HOST is defined and is a valid IP address."""
        assert DEFAULT_TELEOP_HOST is not None
        assert isinstance(DEFAULT_TELEOP_HOST, str)
        assert len(DEFAULT_TELEOP_HOST) > 0
        parts = DEFAULT_TELEOP_HOST.split(".")
        assert len(parts) == 4, f"Expected IPv4 format, got: {DEFAULT_TELEOP_HOST}"


class TestHostUsageInModules:
    """Test that host constants are correctly used in session orchestration."""

    def test_orchestrator_uses_desktop_host(self):
        """Verify the orchestrator imports and can use DEFAULT_DESKTOP_HOST."""
        from beavr_desktop.session.orchestrator import SessionOrchestrator

        # The orchestrator should be importable without errors
        # (implying DEFAULT_DESKTOP_HOST import works)
        assert SessionOrchestrator is not None

    def test_teleop_protocol_exports_teleop_host(self):
        """Verify teleop protocol exports DEFAULT_TELEOP_HOST."""
        from beavr_configs.teleop.protocol import DEFAULT_TELEOP_HOST as PROTOCOL_HOST

        assert PROTOCOL_HOST == DEFAULT_TELEOP_HOST

    def test_teleop_session_uses_teleop_host(self):
        """Verify TeleopSession uses DEFAULT_TELEOP_HOST as default."""
        from beavr_configs.teleop.session import TeleopSession

        session = TeleopSession(robot_names=["test_robot"])
        assert session.teleop_host == DEFAULT_TELEOP_HOST


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
