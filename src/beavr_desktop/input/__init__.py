"""Input handling modules for BEAVR Desktop.

This package contains framework-agnostic input handling logic that can be
used with any UI framework.
"""

from beavr_desktop.input.web_keyboard_broadcaster import (
    KEY_CODES,
    WebKeyboardBroadcaster,
)

__all__ = [
    "WebKeyboardBroadcaster",
    "KEY_CODES",
]
