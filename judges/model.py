"""判定规则与规则包的不可变元数据。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    id: str
    pack: str
    scope: str
    entry_domain: str
    check: object
    default_level: str
    levels: frozenset[str]
    order: int
    # 双报关系只做声明与对账，不参与调度；真正“只报一条”需要另一次判定变更。
    suppresses: frozenset[str] = frozenset()
    suppressed_by: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "levels", frozenset(self.levels))
        object.__setattr__(self, "suppresses", frozenset(self.suppresses))
        object.__setattr__(self, "suppressed_by", frozenset(self.suppressed_by))


@dataclass(frozen=True)
class Pack:
    name: str
    version: str
    engine: str
    ca106_fields: frozenset[str]
    rules: tuple[Rule, ...]
    input_fields: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "ca106_fields", frozenset(self.ca106_fields))
        object.__setattr__(self, "rules", tuple(self.rules))
        object.__setattr__(self, "input_fields", frozenset(self.input_fields))
