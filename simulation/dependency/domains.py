"""有限封闭值域与开放未知值域；开放域不伪造完整枚举。"""
from __future__ import annotations

from dataclasses import dataclass

from .errors import DomainError

KINDS = ("bool", "enum", "entity", "single", "open", "empty")


def _scalar(value):
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return True
    return False


@dataclass(frozen=True)
class Domain:
    kind: str
    values: tuple | None
    complete: bool

    def __post_init__(self):
        if self.kind not in KINDS:
            raise DomainError(f"未知值域类型：{self.kind!r}")
        if self.kind == "open":
            if self.values is not None or self.complete:
                raise DomainError("开放未知值域不得伪装成完整枚举")
            return
        if not isinstance(self.values, tuple) or not self.complete:
            raise DomainError("封闭值域必须是 tuple 且 complete=True")
        for value in self.values:
            if not _scalar(value):
                raise DomainError(f"候选值必须是 JSON 标量，得到 {value!r}")
        if len(set(self.values)) != len(self.values):
            raise DomainError("封闭值域候选值不得重复")
        if self.kind == "bool" and self.values != (True, False):
            raise DomainError("布尔值域必须是 (True, False)")
        if self.kind == "entity" and any(not isinstance(v, str) or not v for v in self.values):
            raise DomainError("实体引用值域必须是非空字符串 ID")

    @classmethod
    def boolean(cls):
        return cls("bool", (True, False), True)

    @classmethod
    def enumeration(cls, values):
        values = tuple(values)
        if not values:
            raise DomainError("枚举值域不能为空；空值域请用 Domain.empty()")
        return cls("enum", values, True)

    @classmethod
    def entity_refs(cls, values):
        values = tuple(values)
        if not values:
            raise DomainError("实体引用枚举不能为空")
        return cls("entity", values, True)

    @classmethod
    def single(cls, value):
        if not _scalar(value):
            raise DomainError("单值必须是 JSON 标量")
        return cls("single", (value,), True)

    @classmethod
    def open_unknown(cls):
        return cls("open", None, False)

    @classmethod
    def empty(cls):
        return cls("empty", (), True)

    def is_complete_enumeration(self) -> bool:
        return self.complete

    def to_dict(self) -> dict:
        return {"kind": self.kind, "values": None if self.values is None else list(self.values),
                "complete": self.complete}
