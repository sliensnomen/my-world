"""受限的测试用状态变化。

**不是业务入口**：本模块产出的覆盖层来源固定为 `test-support`，执行器的有效状态查询
只认 `executor` 来源——测试用变化不会成为正式事件的事实来源。本模块也不实现任何
行动语义（移动、交易、死亡、生产）。
"""
from __future__ import annotations

from .deltas import ORIGIN_TEST_SUPPORT, StateDelta


def test_delta(subject: str, axis: str, value: str | None, *,
               reason: str = "test-support", at: float | None = None) -> StateDelta:
    """造一条测试用状态变化（`origin` 固定为 `test-support`）。"""
    delta = StateDelta(subject=subject, axis=axis, value=value,
                       origin=ORIGIN_TEST_SUPPORT, reason=reason, at=at)
    delta.validate()
    return delta
