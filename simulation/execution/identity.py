"""事件身份类型：`EventId` 与运行身份、快照身份不可混用。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.runtime.identity import IdentityError, RuntimeId, SnapshotId


@dataclass(frozen=True)
class EventId:
    """一次候选事件的稳定身份。"""

    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value:
            raise IdentityError(f"事件身份必须是非空字符串，得到 {self.value!r}")

    def __str__(self) -> str:
        return self.value


def as_event_id(value) -> EventId:
    """接受 `EventId` 或非空字符串；**拒绝运行身份与快照身份**。"""
    if isinstance(value, EventId):
        return value
    if isinstance(value, (RuntimeId, SnapshotId)):
        raise IdentityError(f"这是运行或快照身份，不能当事件身份用：{value!r}")
    if isinstance(value, str) and value:
        return EventId(value)
    raise IdentityError(f"事件身份必须是 EventId 或非空字符串，得到 {value!r}")
