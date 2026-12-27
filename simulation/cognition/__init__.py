"""simulation.cognition —— 主体观察、信息传播、信念与认知隔离系统（PR 04）。"""
from __future__ import annotations

from simulation import Status
from .belief import BeliefClaim, BeliefPolicy, EvidenceItem
from .engine import CognitionEngine
from .errors import CognitionBindingError, CognitionError, CognitionSnapshotError
from .identity import (DeliveryId, EvidenceId, MessageId, ObservationId)
from .observation import ObservationRecord
from .message import Delivery, Message
from .visibility import FeedbackRule, VisibilityRule
from .view import SubjectView
from .audit import CognitionAuditor
from .snapshot import (CognitionSnapshot, load_cognition_snapshot,
                       save_cognition_snapshot)

__all__ = [
    "Status", "BeliefClaim", "BeliefPolicy", "EvidenceItem", "CognitionEngine",
    "CognitionError", "CognitionSnapshotError", "CognitionBindingError",
    "ObservationId", "MessageId", "DeliveryId", "EvidenceId",
    "ObservationRecord", "Message", "Delivery", "VisibilityRule", "FeedbackRule",
    "SubjectView", "CognitionAuditor", "CognitionSnapshot",
    "save_cognition_snapshot", "load_cognition_snapshot",
]
