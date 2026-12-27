"""simulation.runtime —— 独立世界运行时与快照系统（PR 02）。

四个概念：原始世界（只读）／初始世界状态（PR 01）／运行实例 Runtime／快照 Snapshot。
三种身份：运行身份、快照身份、逻辑内容指纹。

语义见 `simulation/runtime/README.md`。测试用的状态变化在 `testsupport` 子模块里，
**不**从本入口导出——它不是业务入口。
"""
from __future__ import annotations

from .clock import ClockError, WorldClock, finite_number
from .deltas import ALLOWED_ORIGINS, AXES, DeltaError, StateDelta
from .identity import (RuntimeId, SnapshotId, content_fingerprint, new_runtime_id,
                       new_snapshot_id)

__all__ = [
    "ALLOWED_ORIGINS", "AXES", "ClockError", "DeltaError", "RuntimeId", "SnapshotId",
    "StateDelta", "WorldClock", "content_fingerprint", "finite_number",
    "new_runtime_id", "new_snapshot_id",
]
