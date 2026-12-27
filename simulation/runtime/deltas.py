"""受控状态变化：`StateDelta` 与提交边界。

V1 的状态变化是**运行期覆盖层**：它不进入 PR 01 的证据体系，不改四值与形态，因此不会
自动补全未知、不会自动选候选、不会消除冲突、不会把作者断言升级为经过事件验证的事实。

提交边界由 `ALLOWED_ORIGINS` 把关：测试用来源（`test-support`）与正式事件执行来源
（`executor`）分开登记——测试覆盖不会自动成为正式事件的事实来源。其它来源一律拒绝。
"""
from __future__ import annotations

from dataclasses import dataclass

from .clock import checked_number

AXES = ("holder", "custodian", "location")
ORIGIN_TEST_SUPPORT = "test-support"
ORIGIN_EXECUTOR = "executor"
#: 允许提交来源的注册表：测试用来源与正式事件执行来源。其它来源一律拒绝。
ALLOWED_ORIGINS = frozenset({ORIGIN_TEST_SUPPORT, ORIGIN_EXECUTOR})

# 正式事件写入凭据（软件架构边界，不是安全沙箱）：来源字符串只用于记录来源，
# 不能单独授予正式写入能力。
_MINT_KEY = object()


class _ExecutorWriteToken:
    __slots__ = ()

    def __init__(self, key):
        if key is not _MINT_KEY:
            raise PermissionError("正式事件写入凭据只能由受控执行入口持有")

    def __repr__(self) -> str:
        return "<ExecutorWriteToken>"


EXECUTOR_WRITE_TOKEN = _ExecutorWriteToken(_MINT_KEY)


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
    ref: str | None = None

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
        if self.ref is not None and (not isinstance(self.ref, str) or not self.ref):
            raise DeltaError(f"ref 必须是非空字符串或 None，得到 {self.ref!r}")
        if self.origin == ORIGIN_EXECUTOR and not self.ref:
            raise DeltaError("正式事件差分必须绑定非空的事件身份 ref")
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
                "origin": self.origin, "reason": self.reason, "at": self.at,
                "ref": self.ref}

    @classmethod
    def from_dict(cls, data) -> "StateDelta":
        if not isinstance(data, dict):
            raise DeltaError(f"状态变化必须是对象，得到 {type(data).__name__}")
        missing = [key for key in ("subject", "axis", "value", "origin", "reason")
                   if key not in data]
        if missing:
            raise DeltaError(f"状态变化缺字段 {missing}")
        delta = cls(data["subject"], data["axis"], data["value"], data["origin"],
                    data["reason"], data.get("at"), data.get("ref"))
        delta.validate()
        return delta
