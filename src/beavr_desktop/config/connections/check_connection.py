import logging

import zmq
from beavr_configs.teleop.vr.network import VRNetworkConfig

logger = logging.getLogger(__name__)


def check_vr_connection(timeout_ms: int = 100) -> bool:
    """Check if VR headset is transmitting data.

    Attempts to receive data on the right hand keypoint port which determines
    if the VR headset is active and sending data.

    Args:
        timeout_ms: Timeout in milliseconds for the check

    Returns:
        True if data is received, False otherwise
    """
    context = zmq.Context()
    socket = context.socket(zmq.PULL)

    # Configure socket
    socket.setsockopt(zmq.RCVTIMEO, timeout_ms)
    socket.setsockopt(zmq.LINGER, 0)
    socket.setsockopt(zmq.CONFLATE, 1)  # Only keep latest message

    # Bind to port
    # Note: VR headset initiates connection (PUSH), so we bind (PULL)
    # or if we are just sniffing...
    # NetMQController.cs says:
    # socket.Connect(address) -> So VR connects to us.
    # Therefore we must Bind.

    port = VRNetworkConfig.rightkeyptPortNum
    addr = f"tcp://*:{port}"

    try:
        socket.bind(addr)

        # Try to receive
        try:
            _ = socket.recv()
            return True
        except zmq.Again:
            return False

    except zmq.ZMQError as e:
        # If address in use, it might mean teleop is already running or another check is active
        # In this case we can't reliably check, but effectively "something" is listening
        logger.debug(f"Could not bind to VR port: {e}")
        return False

    finally:
        socket.close()
        context.term()
