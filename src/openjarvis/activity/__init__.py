"""Activity journal and dashboard layout shared by every Jarvis surface."""

from openjarvis.activity.recorder import attach_activity_recorder
from openjarvis.activity.store import (
    ActivityStore,
    get_activity_store,
    set_activity_store,
)

__all__ = [
    "ActivityStore",
    "attach_activity_recorder",
    "get_activity_store",
    "set_activity_store",
]
