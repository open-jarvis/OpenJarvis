"""JARVIS X extensions for offline-first, online-enhanced assistance."""

from openjarvis.jarvis_x.engine_bridge import EngineBridge, EngineSelection
from openjarvis.jarvis_x.desktop_control import (
    DesktopControlDisabled,
    DesktopControlUnavailable,
    DesktopStatus,
    WindowInfo,
    LocalDesktopController,
)
from openjarvis.jarvis_x.connectivity import Connectivity, ConnectivityState, classify_connectivity, probe_connectivity
from openjarvis.jarvis_x.permissions import ActionRisk, ActionReview, review_action
from openjarvis.jarvis_x.routing import ModelRouter, RouteDecision, TaskKind
from openjarvis.jarvis_x.task_queue import OfflineTaskQueue, QueuedTask
from openjarvis.jarvis_x.vision import LocalVisionAnalyzer, VisionObservation, VisionUnavailable

__all__ = [
    "ActionReview",
    "ActionRisk",
    "Connectivity",
    "DesktopControlDisabled",
    "DesktopControlUnavailable",
    "DesktopStatus",
    "WindowInfo",
    "VisionObservation",
    "VisionUnavailable",
    "EngineBridge",
    "EngineSelection",
    "ConnectivityState",
    "LocalDesktopController",
    "LocalVisionAnalyzer",
    "ModelRouter",
    "OfflineTaskQueue",
    "QueuedTask",
    "RouteDecision",
    "TaskKind",
    "classify_connectivity",
    "probe_connectivity",
    "review_action",
]
