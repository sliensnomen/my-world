"""统一合并 PR01 基础证据、PR03 正式事件值与 PR06 候选/假设。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Status
from simulation.execution.effective import EffectiveValue, EffectiveWorld

from .resolution import ValueState


@dataclass(frozen=True)
class MergedEvidence:
    value_state: str
    evidence_status: Status
    candidates: tuple
    domain_complete: bool
    value: object
    hard: bool
    source: str
    negative_values: tuple

    def to_effective_value(self, axis, subject) -> EffectiveValue:
        if self.evidence_status is Status.BOTH or self.value_state == ValueState.BOTH:
            return EffectiveValue(axis, subject, None, "analysis", None, (), Status.BOTH, "conflict", (), True)
        if self.value is not None or self.value_state == ValueState.RESOLVED:
            return EffectiveValue(axis, subject, self.value,
                                  "event" if self.source == "pr03-event" else self.source,
                                  None, (), Status.TRUE, "determined", (), False)
        return EffectiveValue(axis, subject, None, "analysis", None, (), self.evidence_status,
                              "no-evidence", (), True)


class EvidenceMerger:
    """上下文唯一的证据合并入口；同一对象被解析、world、观察和匹配共享。"""

    def __init__(self, context, unset):
        self._context = context
        self._unset = unset

    def base_facts(self, spec):
        context = self._context
        evidence = spec.evidence_status
        negative = list(spec.negative_values)
        hard = spec.explicit_hard
        source = "explicit" if hard is not self._unset else "none"
        if context._world_state is not None:
            attribute = context._world_state.attributes.get((spec.address.attribute, spec.address.entity_id))
            if attribute is not None:
                if attribute.status is Status.BOTH:
                    evidence = Status.BOTH
                elif evidence is Status.UNKNOWN:
                    evidence = attribute.status
                negative.extend(c.value for c in attribute.candidates if c.negation and not c.support)
                if attribute.resolution in ("determined", "assertion-only") and attribute.value is not None and hard is self._unset:
                    hard, source = attribute.value, "pr01-base"
        if context._runtime is not None and spec.address.stage == "current" and spec.address.attribute != "existence":
            current = EffectiveWorld(context._runtime).effective(spec.address.attribute, spec.address.entity_id)
            if current.base_status is Status.BOTH:
                evidence = Status.BOTH
            if current.value is not None and current.source in ("event", "base", "base-assertion"):
                hard = current.value
                source = "pr03-event" if current.source == "event" else "pr01-base"
        return hard, tuple(dict.fromkeys(negative)), evidence, source

    def merge(self, spec, assignment=None) -> MergedEvidence:
        hard, negative, status, source = self.base_facts(spec)
        domain = spec.domain
        if status is Status.BOTH:
            return MergedEvidence(ValueState.BOTH, Status.BOTH, (), domain.complete, None, False,
                                  "pr01-both", negative)
        assigned = assignment is not None and spec.address in assignment
        assigned_value = assignment[spec.address] if assigned else self._unset
        if hard is not self._unset:
            if assigned and assigned_value != hard:
                return MergedEvidence(ValueState.BOTH, Status.BOTH, (), domain.complete, None, False,
                                      "candidate-vs-hard", negative)
            return MergedEvidence(ValueState.RESOLVED, Status.TRUE, (hard,), True, hard, True, source, negative)
        if assigned:
            if assigned_value in negative:
                return MergedEvidence(ValueState.BOTH, Status.BOTH, (), domain.complete, None, False,
                                      "candidate-vs-negation", negative)
            return MergedEvidence(ValueState.RESOLVED, Status.TRUE, (assigned_value,), domain.complete,
                                  assigned_value, False, "assumption" if spec.address in self._context._assumptions else "candidate", negative)
        if spec.address in self._context._assumptions:
            assumed = self._context._assumptions[spec.address]
            if assumed in negative:
                return MergedEvidence(ValueState.BOTH, Status.BOTH, (), domain.complete, None, False, "assumption-conflict", negative)
            return MergedEvidence(ValueState.RESOLVED, Status.TRUE, (assumed,), domain.complete, assumed, False, "assumption", negative)
        if not domain.complete:
            return MergedEvidence(ValueState.DEFERRED, status, (), False, None, False, "open-domain", negative)
        candidates = tuple(value for value in domain.values if value not in negative)
        if not candidates:
            return MergedEvidence(ValueState.UNSATISFIABLE, status, (), True, None, False, "negative-filter", negative)
        return MergedEvidence(ValueState.DEFERRED, status, candidates, True, None, False, "domain", negative)
