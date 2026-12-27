"""前置条件的独立验证结果（四值 + 支持与否定证据 + 来源标识）。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Evidence, Status
from simulation.runtime.serde import SnapshotError, evidence_from_dict


@dataclass(frozen=True)
class ConditionResult:
    """一个前置条件的独立结论；必要前提才参与整体四值汇总。"""

    name: str
    status: Status | str
    support: tuple[Evidence, ...] = ()
    negation: tuple[Evidence, ...] = ()
    origin_refs: tuple[str, ...] = ()
    detail: str = ""
    required: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError(f"条件名必须是非空字符串：{self.name!r}")
        if not isinstance(self.status, Status):
            object.__setattr__(self, "status", Status(self.status))
        object.__setattr__(self, "support", tuple(self.support))
        object.__setattr__(self, "negation", tuple(self.negation))
        object.__setattr__(self, "origin_refs", tuple(self.origin_refs))
        if not isinstance(self.detail, str):
            raise ValueError(f"detail 必须是字符串：{self.detail!r}")
        if not isinstance(self.required, bool):
            raise ValueError("required 必须是 bool")

    def to_dict(self) -> dict:
        return {
            "name": self.name, "status": self.status.value,
            "support": [e.to_dict() for e in self.support],
            "negation": [e.to_dict() for e in self.negation],
            "origin_refs": list(self.origin_refs), "detail": self.detail,
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, data) -> "ConditionResult":
        if not isinstance(data, dict):
            raise SnapshotError("条件结果必须是对象")
        for key in ("name", "status", "support", "negation", "origin_refs", "detail", "required"):
            if key not in data:
                raise SnapshotError(f"条件结果缺字段 `{key}`")
        try:
            status = Status(data["status"])
        except ValueError as e:
            raise SnapshotError(f"条件状态非法：{data['status']!r}") from e
        return cls(
            name=data["name"], status=status,
            support=tuple(evidence_from_dict(item, f"{data.get('name')}.support[{i}]")
                          for i, item in enumerate(data["support"])),
            negation=tuple(evidence_from_dict(item, f"{data.get('name')}.negation[{i}]")
                           for i, item in enumerate(data["negation"])),
            origin_refs=tuple(data["origin_refs"]), detail=data["detail"],
            required=data["required"],
        )
