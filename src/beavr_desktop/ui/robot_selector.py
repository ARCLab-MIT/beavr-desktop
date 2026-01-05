"""Robot selection utilities for beavr-desktop.

Re-exports from beavr-sim scene registry for convenience.
All robot/scene definitions live in beavr-sim to avoid drift.
"""

# Re-export from beavr-sim - the single source of truth
from beavr_sim.scenes import (
    COMPOSED_ROBOTS,
    ComposedRobot,
    SceneId,
    get_composed_robot,
    get_composed_robot_by_name,
    list_composed_robots,
    list_scenes,
)

__all__ = [
    "ComposedRobot",
    "SceneId",
    "COMPOSED_ROBOTS",
    "list_composed_robots",
    "list_scenes",
    "get_composed_robot",
    "get_composed_robot_by_name",
]
