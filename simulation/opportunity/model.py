"""行动窗口与行动标识；不含任何具体场景名称或时刻常量。"""
from __future__ import annotations

from dataclasses import dataclass
import math

from simulation.runtime.serde import canonical_json

from .errors import ScopeError

DEADLINE_BASES = ("departure", "arrival")


def _check_time(value, name, allow_none=False):
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScopeError(f"{name} 必须是有限数字，得到 {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ScopeError(f"{name} 不能是 NaN/Inf，得到 {value!r}")
    return value


@dataclass(frozen=True)
class Window:
    """机会窗口：起止、端点包含关系、持续时长与到期判据（发车期限或到达期限）。"""

    start: float | int
    end: float | int
    start_inclusive: bool = True
    end_inclusive: bool = True
    duration: float | int = 0
    deadline_basis: str = "departure"

    def __post_init__(self):
        _check_time(self.start, "window.start")
        _check_time(self.end, "window.end")
        _check_time(self.duration, "window.duration")
        if self.end < self.start:
            raise ScopeError(f"窗口终点早于起点：{self.end} < {self.start}")
        if self.duration < 0:
            raise ScopeError("窗口动作持续时长 duration 不能为负")
        if not isinstance(self.start_inclusive, bool) or not isinstance(self.end_inclusive, bool):
            raise ScopeError("窗口端点包含标志必须是布尔值")
        if self.deadline_basis not in DEADLINE_BASES:
            raise ScopeError(f"未知窗口期限类型：{self.deadline_basis!r}，可选 {DEADLINE_BASES}")

    def _in_start_range(self, t) -> bool:
        left = t >= self.start if self.start_inclusive else t > self.start
        return left and self._before_end(t)

    def _before_end(self, value) -> bool:
        return value <= self.end if self.end_inclusive else value < self.end

    def contains(self, t) -> bool:
        return self._in_start_range(t)

    def allows_start(self, t) -> bool:
        """是否允许在时刻 t 启动：发车期限看启动时刻，到达期限看启动+持续后到达时刻。"""
        if self.start is None or t is None:
            return False
        left = t >= self.start if self.start_inclusive else t > self.start
        if not left:
            return False
        if self.deadline_basis == "arrival":
            arrival = t + self.duration
            return arrival <= self.end if self.end_inclusive else arrival < self.end
        return self._before_end(t)

    def to_dict(self) -> dict:
        return {
            "start": self.start, "end": self.end,
            "start_inclusive": self.start_inclusive, "end_inclusive": self.end_inclusive,
            "duration": self.duration, "deadline_basis": self.deadline_basis,
        }

    @classmethod
    def from_dict(cls, data) -> "Window":
        return cls(data["start"], data["end"], data.get("start_inclusive", True),
                   data.get("end_inclusive", True), data.get("duration", 0),
                   data.get("deadline_basis", "departure"))


def _freeze_scalar(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, (tuple, list)):
        return tuple(_freeze_scalar(v) for v in value)
    raise ScopeError(f"行动参数值必须是 JSON 可序列化标量或元组，得到 {value!r}")


@dataclass(frozen=True)
class ActionRef:
    """行动标识：主体、动作类型、参数、阶段与窗口；回应者等参数参与身份，绝不只按名字认行动。"""

    actor: str
    action_type: str
    params: tuple = ()
    stage: str = "current"
    window: Window = Window(0, 1)

    def __post_init__(self):
        for name in ("actor", "action_type", "stage"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ScopeError(f"ActionRef.{name} 必须是非空字符串")
        if not isinstance(self.window, Window):
            raise ScopeError("ActionRef.window 必须是 Window 实例")
        pairs = []
        raw = self.params.items() if isinstance(self.params, dict) else self.params
        for key, value in raw:
            if not isinstance(key, str) or not key:
                raise ScopeError(f"行动参数名必须非空：{key!r}")
            pairs.append((key, _freeze_scalar(value)))
        keys = [k for k, _ in pairs]
        if len(set(keys)) != len(keys):
            raise ScopeError(f"行动参数名重复：{keys}")
        object.__setattr__(self, "params", tuple(sorted(pairs, key=lambda kv: kv[0])))

    def param(self, name, default=None):
        for key, value in self.params:
            if key == name:
                return value
        return default

    def params_dict(self) -> dict:
        return {key: value for key, value in self.params}

    def key(self) -> str:
        return canonical_json([self.actor, self.action_type, [[k, v] for k, v in self.params],
                               self.stage, self.window.to_dict()])

    def to_dict(self) -> dict:
        return {
            "actor": self.actor, "action_type": self.action_type,
            "params": [[k, v] for k, v in self.params], "stage": self.stage,
            "window": self.window.to_dict(), "key": self.key(),
        }

    @classmethod
    def from_dict(cls, data) -> "ActionRef":
        return cls(data["actor"], data["action_type"], tuple((k, v) for k, v in data["params"]),
                   data.get("stage", "current"), Window.from_dict(data["window"]))
