"""未决取值状态、解析结果与条件记录；与 PR01 四值证据状态分开。"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from simulation import Status


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze(item) for item in value)
    return value


def _thaw(value):
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    if isinstance(value, frozenset):
        return sorted((_thaw(item) for item in value), key=repr)
    return value

VALUE_STATES = (
    "Unknown", "Both", "Deferred", "Resolved", "Unsatisfiable",
    "Budget exhausted", "Unsupported",
)


class ValueState:
    UNKNOWN = "Unknown"
    BOTH = "Both"
    DEFERRED = "Deferred"
    RESOLVED = "Resolved"
    UNSATISFIABLE = "Unsatisfiable"
    BUDGET_EXHAUSTED = "Budget exhausted"
    UNSUPPORTED = "Unsupported"


@dataclass(frozen=True)
class VariableResolution:
    address: object
    value_state: str
    candidates: tuple
    evidence_status: Status
    domain_complete: bool
    reason: str = ""

    @property
    def value(self):
        return self.candidates[0] if self.value_state == ValueState.RESOLVED and len(self.candidates) == 1 else None

    def to_dict(self):
        return {"address": self.address.to_dict(), "value_state": self.value_state,
                "candidates": list(self.candidates), "evidence_status": self.evidence_status.value,
                "domain_complete": self.domain_complete, "reason": self.reason}


@dataclass(frozen=True)
class JointResolution:
    value_state: str
    combinations: tuple
    unresolved: tuple
    coverage_complete: bool
    reason: str = ""


@dataclass(frozen=True)
class QueryResult:
    value_state: str
    coverage_complete: bool
    records: tuple
    unresolved: int
    unresolved_addresses: tuple
    expanded_addresses: tuple
    original_variables: int
    expanded_variables: int
    complete_worlds: int | None
    condition_records: int
    evaluation_calls: int
    variable_reads: int
    unresolved_combinations: int
    excluded_count: int
    dedup_baseline: int | None
    history_ref: str
    context_version: int
    trigger: str
    rule_id: str
    rule_version: int
    reason: str = ""
    combination_enumerations: int = 0
    event_evaluations: int = 0
    global_constraint_checks: int = 0
    local_coverage_complete: bool = False
    global_consistency: str = "unverified"
    context_id: str = ""
    runtime_token: tuple = ()
    dependency_version: int = 0

    def to_dict(self):
        return {"value_state": self.value_state, "coverage_complete": self.coverage_complete,
                "records": [record.to_dict() for record in self.records], "metrics": self.metrics,
                "history_ref": self.history_ref, "context_version": self.context_version,
                "trigger": self.trigger, "rule_id": self.rule_id, "rule_version": self.rule_version,
                "unresolved_addresses": [address.to_dict() for address in self.unresolved_addresses],
                "expanded_addresses": [address.to_dict() for address in self.expanded_addresses],
                "reason": self.reason}

    @property
    def expanded_count(self):
        return self.expanded_variables

    @property
    def metrics(self) -> dict:
        return {
            "original_variables": self.original_variables,
            "expanded_variables": self.expanded_variables,
            "complete_worlds": self.complete_worlds,
            "condition_records": self.condition_records,
            "evaluation_calls": self.evaluation_calls,
            "variable_reads": self.variable_reads,
            "unresolved": self.unresolved,
            "excluded": self.excluded_count,
            "combination_enumerations": self.combination_enumerations,
            "event_evaluations": self.event_evaluations,
            "global_constraint_checks": self.global_constraint_checks,
            "local_coverage_complete": self.local_coverage_complete,
            "global_consistency": self.global_consistency,
            "unresolved_combinations": self.unresolved_combinations,
            "dedup_baseline": self.dedup_baseline,
        }


@dataclass(frozen=True)
class ConditionRecord:
    fixed: MappingProxyType
    outcome: MappingProxyType
    rule_version: int
    history_ref: str
    context_id: str = ""
    assumptions: tuple = ()
    runtime_token: tuple = ()
    context_version: int = 0
    dependency_version: int = 0

    def __post_init__(self):
        object.__setattr__(self, "fixed", _freeze(dict(self.fixed)))
        object.__setattr__(self, "outcome", _freeze(dict(self.outcome)))
        object.__setattr__(self, "assumptions", tuple(
            (address, _freeze(value)) for address, value in self.assumptions))
        object.__setattr__(self, "runtime_token", tuple(self.runtime_token))

    def to_dict(self):
        return {"fixed": {a.key(): _thaw(value) for a, value in self.fixed.items()},
                "outcome": _thaw(self.outcome), "rule_version": self.rule_version,
                "history_ref": self.history_ref, "context_id": self.context_id,
                "assumptions": [[a.key(), _thaw(value)] for a, value in self.assumptions]}
