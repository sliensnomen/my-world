"""认知层异常：把主体认知规则错误与客观世界执行区分开。"""
from __future__ import annotations

from simulation.runtime.serde import SnapshotError


class CognitionError(Exception):
    """认知层调用、规则或同步错误（不代表主体行动在世界内失败）。"""


class CognitionSnapshotError(CognitionError, SnapshotError):
    """认知快照损坏、被篡改或与客观历史不一致（同时可被 SnapshotError / CognitionError 接住）。"""


class CognitionBindingError(CognitionError):
    """认知实例试图跨运行实例使用。"""


__all__ = ["CognitionError", "CognitionSnapshotError", "CognitionBindingError"]
