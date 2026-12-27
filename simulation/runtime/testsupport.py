"""受限的测试用状态变化。

**不是业务入口**：V1 的 `Runtime.commit` 只接受 `origin="test-support"`（见
`deltas.ALLOWED_ORIGINS`）。PR 03 登记执行器来源之后，测试用变化仍然留在本模块里，
不会成为绕过事件验证器的正式通道。本模块也不实现任何行动语义（移动、交易、死亡、生产）。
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
