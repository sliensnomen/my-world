"""simulation —— 世界状态只读适配层。

把卡面世界读成「属性 + 证据」。只读：不写文件，不下判语，不做推演。
语义见 simulation/README.md。
"""
from __future__ import annotations

from .evidence import (Anomaly, Attribute, Candidate, Claim, Entity, Evidence,
                       EvidenceKind, Existence, Ordering, Status, Unreadable)
from .timeline import CardRef, TimelineEntry
from .world import WorldState, load_world_state

__all__ = [
    "Anomaly", "Attribute", "Candidate", "CardRef", "Claim", "Entity", "Evidence",
    "EvidenceKind", "Existence", "Ordering", "Status", "TimelineEntry",
    "Unreadable", "WorldState", "load_world_state",
]
