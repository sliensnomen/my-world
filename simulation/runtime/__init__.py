"""simulation.runtime —— 独立世界运行时与快照系统（PR 02）。

四个概念：原始世界（只读）／初始世界状态（PR 01）／运行实例 Runtime／快照 Snapshot。
三种身份：运行身份、快照身份、逻辑内容指纹。

语义见 `simulation/runtime/README.md`。测试用的状态变化在 `testsupport` 子模块里，
**不**从本入口导出——它不是业务入口。
"""
from __future__ import annotations

from .clock import ClockError, WorldClock, checked_number
from .deltas import ALLOWED_ORIGINS, AXES, DeltaError, StateDelta
from .identity import (IdentityError, RuntimeId, SnapshotId, as_runtime_id,
                       as_snapshot_id, content_fingerprint, new_runtime_id,
                       new_snapshot_id)
from .runtime import (InitialState, Runtime, RuntimeOrigin, create_runtime,
                      create_runtime_from_snapshot)
from .serde import SnapshotError, canonical_json, state_from_text, state_to_text
from .snapshot import (SNAPSHOT_FORMAT_VERSION, Snapshot, SnapshotFormatError,
                       SnapshotIntegrityError, SnapshotOrigin)
from .store import SnapshotIOError, load_snapshot, save_snapshot

__all__ = [
    "ALLOWED_ORIGINS", "AXES", "ClockError", "DeltaError", "IdentityError",
    "InitialState", "Runtime", "RuntimeId", "RuntimeOrigin", "SNAPSHOT_FORMAT_VERSION",
    "Snapshot", "SnapshotError", "SnapshotFormatError", "SnapshotIOError", "SnapshotId",
    "SnapshotIntegrityError", "SnapshotOrigin", "StateDelta", "WorldClock",
    "as_runtime_id", "as_snapshot_id", "canonical_json", "checked_number",
    "content_fingerprint", "create_runtime", "create_runtime_from_snapshot",
    "load_snapshot", "new_runtime_id", "new_snapshot_id", "save_snapshot",
    "state_from_text", "state_to_text",
]
