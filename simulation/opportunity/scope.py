"""声明的分析范围；绑定历史前缀、视野、规则与剧目版本及预算边界。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json

from .errors import ScopeError


def _str_tuple(values, field, allow_empty=True):
    out = tuple(values)
    if not allow_empty and not out:
        raise ScopeError(f"AnalysisScope.{field} 不能为空")
    for item in out:
        if not isinstance(item, str) or not item:
            raise ScopeError(f"AnalysisScope.{field} 元素必须是非空字符串，得到 {item!r}")
    return out


@dataclass(frozen=True)
class AnalysisScope:
    """声明一次行动机会分析的范围；任何字段变化都改变 scope_fingerprint。

    horizon 与世界时钟同单位，是**绝对时间终点**而非相对跨度：生效于提案分析时点
    ``proposal.at``（未给 ``at`` 时取当前世界时钟 now），``at > horizon`` 的查询判为范围外。
    """

    history_ref: str
    subjects: tuple
    responders: tuple
    declared_actions: tuple
    horizon: float | int | None
    observation_channels: tuple
    rule_versions: tuple
    repertoire_version: str
    allowed_external: tuple
    concerns: tuple
    combination_budget: int | None = None
    prefix_budget: int | None = None
    stage: str = "current"
    origin_id: str = "base"

    def __post_init__(self):
        if not isinstance(self.history_ref, str) or not self.history_ref:
            raise ScopeError("AnalysisScope.history_ref 必须是非空字符串")
        object.__setattr__(self, "subjects", _str_tuple(self.subjects, "subjects", allow_empty=False))
        object.__setattr__(self, "responders", _str_tuple(self.responders, "responders"))
        object.__setattr__(self, "declared_actions", _str_tuple(self.declared_actions, "declared_actions"))
        object.__setattr__(self, "observation_channels", _str_tuple(self.observation_channels, "observation_channels"))
        object.__setattr__(self, "allowed_external", _str_tuple(self.allowed_external, "allowed_external"))
        object.__setattr__(self, "concerns", _str_tuple(self.concerns, "concerns"))
        if self.horizon is not None and (isinstance(self.horizon, bool) or not isinstance(self.horizon, (int, float))):
            raise ScopeError("AnalysisScope.horizon 必须是数字或 None")
        if not isinstance(self.repertoire_version, str) or not self.repertoire_version:
            raise ScopeError("AnalysisScope.repertoire_version 必须是非空字符串（剧目版本）")
        if not isinstance(self.stage, str) or not self.stage or not isinstance(self.origin_id, str) or not self.origin_id:
            raise ScopeError("AnalysisScope.stage 与 origin_id 必须非空")
        rv = []
        for item in self.rule_versions:
            if len(item) != 2 or not isinstance(item[0], str) or isinstance(item[1], bool) or not isinstance(item[1], int):
                raise ScopeError(f"rule_versions 项必须是 (rule_id, int_version)：{item!r}")
            rv.append((item[0], item[1]))
        object.__setattr__(self, "rule_versions", tuple(sorted(rv)))
        for field_name in ("combination_budget", "prefix_budget"):
            value = getattr(self, field_name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ScopeError(f"AnalysisScope.{field_name} 必须是非负整数或 None")

    def to_dict(self) -> dict:
        return {
            "history_ref": self.history_ref, "subjects": list(self.subjects),
            "responders": list(self.responders), "declared_actions": list(self.declared_actions),
            "horizon": self.horizon, "observation_channels": list(self.observation_channels),
            "rule_versions": [[r, v] for r, v in self.rule_versions],
            "repertoire_version": self.repertoire_version,
            "allowed_external": list(self.allowed_external), "concerns": list(self.concerns),
            "combination_budget": self.combination_budget, "prefix_budget": self.prefix_budget,
            "stage": self.stage, "origin_id": self.origin_id,
        }

    def fingerprint(self) -> str:
        return content_fingerprint(canonical_json(self.to_dict()))
