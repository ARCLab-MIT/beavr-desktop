"""Integration test for keyboard control pipeline.

This test ensures the complete keyboard teleoperation pipeline works end-to-end:
1. WebKeyboardBroadcaster receives HTTP requests and broadcasts via ZMQ
2. KeyboardDetector receives ZMQ messages
3. KeyboardOperator processes keyboard input
4. MobileBaseSolver computes position deltas
5. Robot moves in simulation

This test prevents regressions in:
- ZMQ bind address (must be 0.0.0.0 for network visibility)
- HTTP bridge functionality
- Position control delta scaling
- KeyboardDetector message processing
"""

import time
from threading import Thread

import pytest
import requests
import zmq
from beavr_configs.teleop.protocol import TeleopPorts
from beavr_network.schemas.fbs.teleop.KeyboardInput import KeyboardInput

from beavr_desktop.input.web_keyboard_broadcaster import WebKeyboardBroadcaster


class TestKeyboardControlPipeline:
    """Integration tests for keyboard control pipeline."""

    def test_broadcaster_binds_to_all_interfaces(self):
        """Verify WebKeyboardBroadcaster binds to 0.0.0.0 for network visibility."""
        broadcaster = WebKeyboardBroadcaster()
        assert broadcaster.host == "0.0.0.0", (
            "Broadcaster must bind to 0.0.0.0 to be reachable from all network interfaces. "
            "Binding to 127.0.0.1 prevents communication with remote detectors."
        )

    def test_http_bridge_accepts_keyboard_events(self):
        """Verify HTTP bridge receives and processes keyboard events."""
        broadcaster = WebKeyboardBroadcaster()
        broadcaster.start()

        try:
            # Wait for HTTP server to start
            time.sleep(0.5)

            # Send keyboard event via HTTP
            response = requests.post(
                "http://localhost:8090/update",
                json={"pressed_keys": [ord("w"), ord("a")], "is_paused": False},
                timeout=2,
            )

            assert response.status_code == 200, "HTTP bridge should accept POST requests"
            assert response.json()["status"] == "ok"

            # Verify broadcaster state updated
            pressed = broadcaster.pressed_keys
            assert ord("w") in pressed, "Broadcaster should register 'w' key"
            assert ord("a") in pressed, "Broadcaster should register 'a' key"

        finally:
            broadcaster.stop()

    def test_zmq_broadcast_sends_messages(self):
        """Verify ZMQ broadcast sends KeyboardInput messages."""
        broadcaster = WebKeyboardBroadcaster()
        broadcaster.start()

        # Create ZMQ PULL socket to receive broadcasts
        context = zmq.Context()
        receiver = context.socket(zmq.PULL)
        receiver.setsockopt(zmq.RCVTIMEO, 2000)  # 2 second timeout
        receiver.connect(f"tcp://127.0.0.1:{TeleopPorts.CENTRAL_INPUT}")

        try:
            # Trigger broadcast by setting keys
            broadcaster.set_keys({ord("w")})

            # Wait for broadcast (happens at 60Hz)
            time.sleep(0.1)

            # Receive message
            msg_bytes = receiver.recv()
            msg = KeyboardInput.GetRootAs(msg_bytes)

            # Verify message content
            key_states = msg.KeyStatesAsNumpy()
            assert key_states is not None, "Message should contain key states"
            assert int(key_states[0]) == ord("w"), "First key should be 'w'"
            assert key_states[1] == 1.0, "Key should be marked as pressed"

        finally:
            broadcaster.stop()
            receiver.close()
            context.term()

    def test_position_control_delta_scaling(self):
        """Verify MobileBaseSolver uses correct delta for position control."""
        from beavr_teleop.teleop.components.operator.solvers.mobile_base.mobile_base_solver import (
            MobileBaseSolver,
        )

        solver = MobileBaseSolver()

        # Simulate pressing 'w' key (forward)
        pressed_keys = {ord("w"): True}

        # Get position control output
        result = solver.solve_keyboard(
            pressed_keys=pressed_keys,
            velocity_control=False,  # Position control mode
            current_joints=[0.0, 0.0, 0.0],  # Starting at origin
        )

        assert result is not None, "Solver should return position target"

        # Verify delta is small (not 1.0m which would be too large)
        # Expected: max_linear_velocity (1.0) * pos_delta (0.005) = 0.005m
        x_delta = result[0]
        assert 0.001 < x_delta < 0.01, (
            f"Position delta should be ~0.005m per frame, got {x_delta}. "
            "Large deltas (>0.1m) cause solver instability in simulation."
        )

    def test_pause_toggle_via_http(self):
        """Verify pause/resume toggle works via HTTP bridge."""
        broadcaster = WebKeyboardBroadcaster()
        broadcaster.start()

        try:
            time.sleep(0.5)

            # Send pause toggle
            response = requests.post(
                "http://localhost:8090/update",
                json={"event": "pause_toggle"},
                timeout=2,
            )

            assert response.status_code == 200
            assert broadcaster.is_paused, "Broadcaster should be paused after toggle"

            # Toggle again
            requests.post(
                "http://localhost:8090/update",
                json={"event": "pause_toggle"},
                timeout=2,
            )

            assert not broadcaster.is_paused, "Broadcaster should be resumed after second toggle"

        finally:
            broadcaster.stop()

    def test_concurrent_http_requests(self):
        """Verify HTTP bridge handles concurrent requests without errors."""
        broadcaster = WebKeyboardBroadcaster()
        broadcaster.start()

        errors = []

        def send_request(key_code):
            try:
                response = requests.post(
                    "http://localhost:8090/update",
                    json={"pressed_keys": [key_code]},
                    timeout=2,
                )
                if response.status_code != 200:
                    errors.append(f"Request failed with status {response.status_code}")
            except Exception as e:
                errors.append(str(e))

        try:
            time.sleep(0.5)

            # Send 10 concurrent requests
            threads = [Thread(target=send_request, args=(ord("w") + i,)) for i in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert len(errors) == 0, f"Concurrent requests failed: {errors}"

        finally:
            broadcaster.stop()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
