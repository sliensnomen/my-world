"""条件机会记录：四值/前提判定、量化结论、计算完成度各占一栏，附证据、窗口、成本、控制权与绑定。"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType

from simulation import Status

from .model import ActionRef, Window

QUANTIFIERS = ("all_feasible", "partial_feasible", "all_infeasible", "undetermined")
COMPLETIONS = ("complete", "budget-exhausted", "unsupported", "global-unsatisfiable", "global-unverified")
PR03_VERDICTS = ("valid", "rejected", "unresolved", "conflict")


def _freeze_json(value):
    if isinstance(value, MappingProxyType):
        return MappingProxyType({k: _freeze_json(v) for k, v in value.items()})
    if isinstance(value, dict):
        return MappingProxyType({str(k): _freeze_json(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(v) for v in value)
    return value


def thaw_json(value):
    if isinstance(value, MappingProxyType):
        return {k: thaw_json(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [thaw_json(v) for v in value]
    return value


@dataclass(frozen=True)
class ConditionItem:
    """一条前提条件的证据状态、详情与原始证据引用（保留支持/否定证据的完整 JSON 串）。"""

    name: str
    status: Status
    detail: str = ""
    origin_refs: tuple = ()
    support: tuple = ()
    negation: tuple = ()

    def __post_init__(self):
        object.__setattr__(self, "origin_refs", tuple(self.origin_refs))
        object.__setattr__(self, "support", _freeze_json(tuple(self.support)))
        object.__setattr__(self, "negation", _freeze_json(tuple(self.negation)))

    def to_dict(self):
        return {
            "name": self.name, "status": self.status.value, "detail": self.detail,
            "origin_refs": list(self.origin_refs), "support": thaw_json(self.support),
            "negation": thaw_json(self.negation),
        }


@dataclass(frozen=True)
class OpportunityRecord:
    """只读条件机会记录；研究侧使用，绝不作为主体菜单的直接输入。"""

    action: ActionRef
    controller: str
    window_open: bool
    premise_verdict: str | None
    verdicts: tuple
    quantifier: str
    completion: str
    conditions: tuple = ()
    costs: tuple = ()
    permission_authority: str | None = None
    responder_options: tuple = ()
    possible_feedback: tuple = ()
    consequences: tuple = ()
    feasible_witnesses: tuple = ()
    infeasible_witnesses: tuple = ()
    in_scope: bool = True
    source: str = "pr06-lazy"
    rule_versions: tuple = ()
    pr06_value_state: str | None = None
    pr06_global_consistency: str | None = None
    pr06_coverage_complete: bool | None = None
    pr06_metrics: MappingProxyType = field(default_factory=lambda: MappingProxyType({}))
    metrics: MappingProxyType = field(default_factory=lambda: MappingProxyType({}))
    scope_fingerprint: str = ""
    history_ref: str = ""
    origin_id: str = "base"
    runtime_token: tuple = ()
    context_version: int = 0
    dependency_version: int = 0
    view_fingerprints: tuple = ()
    _pr06_query: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self.premise_verdict is not None and self.premise_verdict not in PR03_VERDICTS:
            raise ValueError(f"premise_verdict 必须属于 PR03 四值判定 {PR03_VERDICTS}：{self.premise_verdict!r}")
        if self.quantifier not in QUANTIFIERS:
            raise ValueError(f"非法量化结论：{self.quantifier!r}")
        if self.completion not in COMPLETIONS:
            raise ValueError(f"非法计算完成度：{self.completion!r}")
        object.__setattr__(self, "verdicts", tuple(self.verdicts))
        object.__setattr__(self, "conditions", tuple(self.conditions))
        object.__setattr__(self, "costs", tuple(self.costs))
        object.__setattr__(self, "responder_options", tuple(self.responder_options))
        object.__setattr__(self, "possible_feedback", tuple(self.possible_feedback))
        object.__setattr__(self, "consequences", _freeze_json(tuple(self.consequences)))
        object.__setattr__(self, "feasible_witnesses", _freeze_json(tuple(feasible_witnesses_tuple(self.feasible_witnesses))))
        object.__setattr__(self, "infeasible_witnesses", _freeze_json(tuple(feasible_witnesses_tuple(self.infeasible_witnesses))))
        object.__setattr__(self, "rule_versions", tuple((r, int(v)) for r, v in self.rule_versions))
        object.__setattr__(self, "metrics", MappingProxyType(dict(self.metrics)))
        object.__setattr__(self, "pr06_metrics", MappingProxyType(dict(self.pr06_metrics)))
        object.__setattr__(self, "runtime_token", tuple(self.runtime_token))
        object.__setattr__(self, "view_fingerprints", tuple(self.view_fingerprints))

    @property
    def tryable_objective(self) -> bool:
        """客观角度是否有任何已证可行机会（窗口未关且存在可行见证/全部可行）；预算不足不据此宣称有机会。"""
        return (self.in_scope and self.window_open and
                self.quantifier in ("all_feasible", "partial_feasible") and
                self.completion == "complete" and self.premise_verdict in ("valid", None))

    def to_dict(self) -> dict:
        return {
            "action": self.action.to_dict(), "controller": self.controller,
            "window_open": self.window_open, "premise_verdict": self.premise_verdict,
            "verdicts": list(self.verdicts), "quantifier": self.quantifier, "completion": self.completion,
            "conditions": [c.to_dict() for c in self.conditions], "costs": thaw_json(self.costs),
            "permission_authority": self.permission_authority,
            "responder_options": list(self.responder_options),
            "possible_feedback": list(self.possible_feedback),
            "consequences": thaw_json(self.consequences),
            "feasible_witnesses": thaw_json(self.feasible_witnesses),
            "infeasible_witnesses": thaw_json(self.infeasible_witnesses),
            "in_scope": self.in_scope, "source": self.source,
            "rule_versions": [[r, v] for r, v in self.rule_versions],
            "pr06_value_state": self.pr06_value_state,
            "pr06_global_consistency": self.pr06_global_consistency,
            "pr06_coverage_complete": self.pr06_coverage_complete,
            "pr06_metrics": thaw_json(self.pr06_metrics),
            "metrics": thaw_json(self.metrics), "scope_fingerprint": self.scope_fingerprint,
            "history_ref": self.history_ref, "origin_id": self.origin_id,
            "runtime_token": list(self.runtime_token), "context_version": self.context_version,
            "dependency_version": self.dependency_version, "view_fingerprints": [list(v) for v in self.view_fingerprints],
        }


def feasible_witnesses_tuple(values):
    return tuple(MappingProxyType(dict(v)) if isinstance(v, dict) else v for v in values)
