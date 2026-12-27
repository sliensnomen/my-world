"""世界时钟：自然语言纪年与逻辑时间分离，单调不倒退，同刻允许多个事件。

未知时间就是未知（`None`），**绝不转成零**。初始世界时间不替作者选：时钟初值为 `None`
（未锚定），另记 `known_horizon`（初始世界时间线上最大的 `when_sort`；没有有序事件则为
`None`）。首次推进即锚定，且不得早于已知上界；之后不得倒退，同刻允许相等。

**数值语义**：整数就是整数，不被无条件转成浮点数——`4` 与 `4.0` 在 JSON 里是两份不同的
文本，内容指纹也不同，所以往返必须原样保留。超出双精度安全整数范围（绝对值 > 2**53）的
整数明确拒绝，不静默丢精度。

**跨字段不变量**（构造与载入都校验）：未锚定 ↔ 没有 `now`；已锚定 ↔ 有 `now` 且不早于
`known_horizon`。V1 不产生 `restored` 锚定标记——「从快照恢复」由运行实例的来源记录。
本模块不实现事件调度器，也不记录推进历史。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

ANCHOR_UNANCHORED = "unanchored"
ANCHOR_EXPLICIT = "explicit"
ANCHORS = (ANCHOR_UNANCHORED, ANCHOR_EXPLICIT)
MAX_SAFE_INT = 2 ** 53


class ClockError(ValueError):
    """推进、构造或重建世界时钟被拒绝。"""


def checked_number(value, what: str):
    """有限数字，**类型原样保留**；`bool` / `NaN` / `Infinity` / 超范围整数一律拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ClockError(f"{what}必须是有限数字，得到 {value!r}")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise ClockError(f"{what}必须是有限数字，得到 {value!r}")
    if isinstance(value, int) and abs(value) > MAX_SAFE_INT:
        raise ClockError(f"{what}超出支持范围（整数绝对值不得超过 2**53）：{value!r}")
    return value


@dataclass(frozen=True)
class WorldClock:
    now: float | int | None = None
    known_horizon: float | int | None = None
    anchor: str = ANCHOR_UNANCHORED

    def __post_init__(self) -> None:
        for name in ("now", "known_horizon"):
            value = getattr(self, name)
            if value is not None:
                checked_number(value, f"{name} ")
        if self.anchor not in ANCHORS:
            raise ClockError(f"世界时钟的 anchor 非法：{self.anchor!r}（只认 {ANCHORS}）")
        if self.now is None and self.anchor != ANCHOR_UNANCHORED:
            raise ClockError(f"anchor={self.anchor!r} 却没有 now：只有未锚定才能没有时间")
        if self.now is not None and self.anchor != ANCHOR_EXPLICIT:
            raise ClockError(f"已有 now 却标成 anchor={self.anchor!r}：只有已锚定才能有时间")
        if (self.now is not None and self.known_horizon is not None
                and self.now < self.known_horizon):
            raise ClockError(f"世界时间早于已知上界：now={self.now!r} < "
                             f"known_horizon={self.known_horizon!r}")

    def advance(self, to) -> "WorldClock":
        """推进到 `to`，返回新时钟（不改原对象）。"""
        value = checked_number(to, "世界时间")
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
        return cls(data["now"], data["known_horizon"], data["anchor"])
