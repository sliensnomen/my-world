"""未决取值状态、解析结果与条件记录；与 PR01 四值证据状态分开。"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from simulation import Status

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
    dedup_baseline: int
    history_ref: str
    context_version: int
    trigger: str
    rule_id: str
    rule_version: int
    reason: str = ""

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
            "unresolved_combinations": self.unresolved_combinations,
            "dedup_baseline": self.dedup_baseline,
        }


@dataclass(frozen=True)
class ConditionRecord:
    fixed: MappingProxyType
    outcome: MappingProxyType
    rule_version: int
    history_ref: str

    def __post_init__(self):
        object.__setattr__(self, "fixed", MappingProxyType(dict(self.fixed)))
        object.__setattr__(self, "outcome", MappingProxyType(dict(self.outcome)))

    def to_dict(self):
        return {"fixed": {a.key(): value for a, value in self.fixed.items()},
                "outcome": dict(self.outcome), "rule_version": self.rule_version,
                "history_ref": self.history_ref}
