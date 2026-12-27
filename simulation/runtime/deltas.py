"""受控状态变化：`StateDelta` 与提交边界。

V1 的状态变化是**运行期覆盖层**：它不进入 PR 01 的证据体系，不改四值与形态，因此不会
自动补全未知、不会自动选候选、不会消除冲突、不会把作者断言升级为经过事件验证的事实。

提交边界由 `ALLOWED_ORIGINS` 把关——V1 只登记测试用来源，测试用变化因此不能成为绕过未来
事件验证器的正式业务入口。PR 03 的执行器要提交变更，先在这里登记自己的来源。
"""
from __future__ import annotations

from dataclasses import dataclass

from .clock import checked_number

AXES = ("holder", "custodian", "location")
ORIGIN_TEST_SUPPORT = "test-support"
#: 允许提交来源的注册表。V1 只有测试用来源；PR 03 登记执行器来源。
ALLOWED_ORIGINS = frozenset({ORIGIN_TEST_SUPPORT})


class DeltaError(ValueError):
    """状态变化被拒绝。"""


@dataclass(frozen=True)
class StateDelta:
    """一次运行期声明：某客体在某属性上当前取某值（`value=None` 表示撤回覆盖）。"""

    subject: str
    axis: str
    value: str | None
    origin: str
    reason: str
    at: float | None = None

    def validate(self) -> None:
        if not isinstance(self.subject, str) or not self.subject:
            raise DeltaError(f"subject 必须是非空字符串，得到 {self.subject!r}")
        if self.axis not in AXES:
            raise DeltaError(f"axis 必须是 {AXES} 之一，得到 {self.axis!r}")
        if self.value is not None and (not isinstance(self.value, str) or not self.value):
            raise DeltaError(f"value 必须是非空字符串或 None，得到 {self.value!r}")
        if not isinstance(self.origin, str) or not self.origin:
            raise DeltaError(f"origin 必须是非空字符串，得到 {self.origin!r}")
        if not isinstance(self.reason, str):
            raise DeltaError(f"reason 必须是字符串，得到 {self.reason!r}")
        if self.origin not in ALLOWED_ORIGINS:
            # 提交与恢复走同一条校验：未登记的来源在两边都被拒绝
            raise DeltaError(f"未登记的来源 {self.origin!r}："
                             f"V1 只接受 {sorted(ALLOWED_ORIGINS)}")
        if self.at is not None:
            try:
                checked_number(self.at, "at ")
            except ValueError as e:
                raise DeltaError(str(e)) from e

    def to_dict(self) -> dict:
        return {"subject": self.subject, "axis": self.axis, "value": self.value,
                "origin": self.origin, "reason": self.reason, "at": self.at}

    @classmethod
    def from_dict(cls, data) -> "StateDelta":
        if not isinstance(data, dict):
            raise DeltaError(f"状态变化必须是对象，得到 {type(data).__name__}")
        missing = [key for key in ("subject", "axis", "value", "origin", "reason")
                   if key not in data]
        if missing:
            raise DeltaError(f"状态变化缺字段 {missing}")
        delta = cls(data["subject"], data["axis"], data["value"], data["origin"],
                    data["reason"], data.get("at"))
        delta.validate()
        return delta
