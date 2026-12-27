"""世界时钟：自然语言纪年与逻辑时间分离，单调不倒退，同刻允许多个事件。

未知时间就是未知（`None`），**绝不转成零**。初始世界时间不替作者选：时钟初值为 `None`
（未锚定），另记 `known_horizon`（初始世界时间线上最大的 `when_sort`；没有有序事件则为
`None`）。首次推进即锚定，且不得早于已知上界；之后不得倒退，同刻允许相等。

恢复旧快照可以回到历史时点，之后同样不得倒退。时钟的 `anchor` 记录「这个时间值当初是
怎么锚定的」，「从快照恢复」这件事由运行实例的来源（`RuntimeOrigin`）记录——所以恢复后再
拍快照，逻辑内容与原快照一致。
本模块不实现事件调度器，也不记录推进历史。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

ANCHOR_UNANCHORED = "unanchored"
ANCHOR_EXPLICIT = "explicit"
ANCHOR_RESTORED = "restored"
ANCHORS = (ANCHOR_UNANCHORED, ANCHOR_EXPLICIT, ANCHOR_RESTORED)


class ClockError(ValueError):
    """推进或重建世界时钟被拒绝。"""


def finite_number(value, what: str) -> float:
    """有限数字：`bool` / `NaN` / `Infinity` 一律拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ClockError(f"{what}必须是有限数字，得到 {value!r}")
    number = float(value)
    if math.isnan(number) or math.isinf(number):
        raise ClockError(f"{what}必须是有限数字，得到 {value!r}")
    return number


@dataclass(frozen=True)
class WorldClock:
    now: float | None = None
    known_horizon: float | None = None
    anchor: str = ANCHOR_UNANCHORED

    def advance(self, to) -> "WorldClock":
        """推进到 `to`，返回新时钟（不改原对象）。"""
        value = finite_number(to, "世界时间")
        if self.now is None:
            if self.known_horizon is not None and value < self.known_horizon:
                raise ClockError("首次锚定不得早于世界已知最新时刻："
                                 f"to={value!r} < known_horizon={self.known_horizon!r}")
            return WorldClock(value, self.known_horizon, ANCHOR_EXPLICIT)
        if value < self.now:
            raise ClockError(f"世界时钟不得倒退：to={value!r} < now={self.now!r}")
        return WorldClock(value, self.known_horizon, self.anchor)

    def to_dict(self) -> dict:
        return {"now": self.now, "known_horizon": self.known_horizon, "anchor": self.anchor}

    @classmethod
    def from_dict(cls, data) -> "WorldClock":
        if not isinstance(data, dict):
            raise ClockError(f"世界时钟必须是对象，得到 {type(data).__name__}")
        for key in ("now", "known_horizon", "anchor"):
            if key not in data:
                raise ClockError(f"世界时钟缺字段 `{key}`")
        now = None if data["now"] is None else finite_number(data["now"], "now ")
        horizon = (None if data["known_horizon"] is None
                   else finite_number(data["known_horizon"], "known_horizon "))
        anchor = data["anchor"]
        if anchor not in ANCHORS:
            raise ClockError(f"世界时钟的 anchor 非法：{anchor!r}")
        return cls(now, horizon, anchor)
