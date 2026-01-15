"""Framework-agnostic keyboard input broadcaster.

This module provides the core business logic for broadcasting keyboard state
over ZMQ to the BEAVR teleop system. It is designed to be framework-agnostic
so it can be called from any UI (Streamlit, Flask, React, etc.).

The broadcaster uses the same protocol as KeyboardInputPlayer/KeyboardBroadcaster,
publishing KeyboardInput FlatBuffer messages to port 8089.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING

import numpy as np
import zmq
from beavr_configs.core.enums import HandSide
from beavr_configs.teleop.protocol import TeleopPorts
from beavr_network.schemas.fbs.teleop.Command import Command
from beavr_network.schemas.fbs.teleop.IsRelative import IsRelative
from beavr_network.schemas.message_builder import KeyboardInputBuilder

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

# Maximum number of keys we can encode (matches KeyboardDetector)
MAX_KEYS = 32

# Key codes for WASD mobile base control (ASCII)
KEY_CODES = {
    "w": ord("w"),  # 119 - Forward
    "a": ord("a"),  # 97 - Left strafe
    "s": ord("s"),  # 115 - Backward
    "d": ord("d"),  # 100 - Right strafe
    "q": ord("q"),  # 113 - Rotate counter-clockwise
    "e": ord("e"),  # 101 - Rotate clockwise
    "space": 32,  # Stop/brake
    "esc": 27,  # Pause/resume toggle
}


class WebKeyboardBroadcaster:
    """Framework-agnostic keyboard input broadcaster.

    Publishes keyboard state over ZMQ to the teleop system.
    Can be called from any UI framework (Streamlit, Flask, React, etc.)

    Usage:
        broadcaster = WebKeyboardBroadcaster()
        broadcaster.start()

        # On key press:
        broadcaster.press_key(ord('w'))

        # On key release:
        broadcaster.release_key(ord('w'))

        # Or set all keys at once:
        broadcaster.set_keys({ord('w'), ord('a')})

        # Cleanup:
        broadcaster.stop()
    """

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = TeleopPorts.CENTRAL_INPUT,
        broadcast_rate_hz: float = 60.0,
    ):
        """Initialize the keyboard broadcaster.

        Args:
            host: Host address to bind to
            port: ZMQ port for broadcasting (default: 8089)
            broadcast_rate_hz: Rate to broadcast key state updates
        """
        self.host = host
        self.port = port
        self.broadcast_interval = 1.0 / broadcast_rate_hz

        # Key state
        self._pressed_keys: set[int] = set()
        self._lock = threading.Lock()

        # Command state
        self._current_command = Command.resume
        self._is_paused = False

        # ZMQ socket (lazy init)
        self._context: zmq.Context | None = None
        self._socket: zmq.Socket | None = None

        # Message builder
        self._builder = KeyboardInputBuilder()

        # Background broadcast thread
        self._broadcast_thread: threading.Thread | None = None
        self._running = False

        # HTTP Server for web bridge
        self._http_server: HTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self.http_port = 8090

        logger.info(f"WebKeyboardBroadcaster initialized: {host}:{port}, bridge: {self.http_port}")

    def start(self) -> None:
        """Start the broadcaster and background broadcast loop."""
        if self._running:
            logger.warning("WebKeyboardBroadcaster already running")
            return

        # Initialize ZMQ
        from beavr_network.network.utils import create_push_socket

        self._context = zmq.Context.instance()
        self._socket = create_push_socket(self.host, self.port)

        # Start background broadcast thread
        self._running = True
        self._broadcast_thread = threading.Thread(
            target=self._broadcast_loop,
            name="WebKeyboardBroadcaster",
            daemon=True,
        )
        self._broadcast_thread.start()

        # Start HTTP bridge server
        self._start_http_bridge()

        logger.info(f"⌨️  WebKeyboardBroadcaster started (ZMQ: {self.port}, HTTP: {self.http_port})")

    def stop(self) -> None:
        """Stop the broadcaster and release resources."""
        self._running = False

        if self._broadcast_thread:
            self._broadcast_thread.join(timeout=1.0)
            self._broadcast_thread = None

        if self._socket:
            self._socket.close()
            self._socket = None

        if self._http_server:
            self._http_server.shutdown()
            self._http_server = None

        logger.info("🛑 WebKeyboardBroadcaster stopped")

    def press_key(self, key_code: int) -> None:
        """Register a key press.

        Args:
            key_code: ASCII key code (e.g., ord('w') = 119)
        """
        with self._lock:
            self._pressed_keys.add(key_code)

    def release_key(self, key_code: int) -> None:
        """Register a key release.

        Args:
            key_code: ASCII key code (e.g., ord('w') = 119)
        """
        with self._lock:
            self._pressed_keys.discard(key_code)

    def set_keys(self, pressed_keys: set[int]) -> None:
        """Set the complete set of currently pressed keys.

        This is useful when the UI tracks all key states and wants to
        update them atomically.

        Args:
            pressed_keys: Set of ASCII key codes that are pressed
        """
        with self._lock:
            self._pressed_keys = pressed_keys.copy()

    def toggle_pause(self) -> bool:
        """Toggle pause/resume state.

        Returns:
            True if now paused, False if now active
        """
        self._is_paused = not self._is_paused
        self._current_command = Command.pause if self._is_paused else Command.resume
        state_str = "PAUSED" if self._is_paused else "ACTIVE"
        logger.info(f"⌨️  Keyboard control {state_str}")
        return self._is_paused

    @property
    def is_paused(self) -> bool:
        """Check if keyboard control is paused."""
        return self._is_paused

    @property
    def pressed_keys(self) -> set[int]:
        """Get copy of currently pressed keys."""
        with self._lock:
            return self._pressed_keys.copy()

    def broadcast(self) -> None:
        """Manually broadcast the current key state.

        This is called automatically by the background thread, but can
        also be called manually if immediate broadcast is needed.
        """
        if not self._socket:
            return

        # Encode pressed keys
        with self._lock:
            key_states = self._encode_keys(self._pressed_keys)

        # Build message
        msg = self._builder.build_keyboard_input(
            hand_side=HandSide.right,  # Broadcaster is side-agnostic
            key_states=key_states,
            is_relative=IsRelative.absolute,
            command=self._current_command,
        )

        # Send
        try:
            self._socket.send(msg, zmq.NOBLOCK)
            if self._pressed_keys:
                logger.warning(f"📡 ZMQ Broadcast keys: {self._pressed_keys}, cmd: {self._current_command}")
        except zmq.Again:
            pass  # Socket buffer full, skip this frame
        except Exception as e:
            logger.warning(f"Error broadcasting keyboard event: {e}")

    def _encode_keys(self, pressed_keys: set[int]) -> np.ndarray:
        """Encode pressed keys into array format.

        Format: [key_code, is_pressed, key_code, is_pressed, ...]

        Args:
            pressed_keys: Set of key codes that are pressed

        Returns:
            Float32 array for FlatBuffer message
        """
        key_states = np.zeros(MAX_KEYS * 2, dtype=np.float32)

        for i, key_code in enumerate(sorted(pressed_keys)[:MAX_KEYS]):
            key_states[i * 2] = float(key_code)
            key_states[i * 2 + 1] = 1.0

        return key_states

    def _broadcast_loop(self) -> None:
        """Background thread that broadcasts key state at fixed rate."""
        while self._running:
            start_time = time.time()

            self.broadcast()

            # Sleep for remaining interval
            elapsed = time.time() - start_time
            sleep_time = self.broadcast_interval - elapsed
            if sleep_time > 0:
                time.sleep(sleep_time)

    def _start_http_bridge(self) -> None:
        """Start the HTTP server thread to receive web events."""
        broadcaster = self

        class KeyboardBridgeHandler(BaseHTTPRequestHandler):
            def do_OPTIONS(self):
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok"}).encode())

            def do_POST(self):
                try:
                    content_length = int(self.headers["Content-Length"])
                    post_data = self.rfile.read(content_length)
                    data = json.loads(post_data)

                    # Update broadcaster state
                    if "pressed_keys" in data:
                        broadcaster.set_keys(set(data["pressed_keys"]))

                    if "event" in data and data["event"] == "pause_toggle":
                        broadcaster.toggle_pause()

                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "ok"}).encode())
                except Exception as e:
                    logger.error(f"Error handling keyboard bridge POST: {e}")
                    self.send_response(500)
                    self.end_headers()

            def log_message(self, format, *args):
                # Suppress noisy HTTP logs
                pass

        try:
            self._http_server = HTTPServer(("0.0.0.0", self.http_port), KeyboardBridgeHandler)
            self._http_thread = threading.Thread(
                target=self._http_server.serve_forever,
                name="WebKeyboardBridge",
                daemon=True,
            )
            self._http_thread.start()
            logger.info(f"🌐 HTTP Keyboard Bridge active on port {self.http_port}")
        except Exception as e:
            logger.error(f"Failed to start HTTP bridge: {e}")
