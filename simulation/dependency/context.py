"""分支内独立的因果分析与延迟实例化上下文；不提交正式世界状态。"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice, product
import math
from types import MappingProxyType

from simulation import Status
from simulation.execution.effective import EffectiveValue, EffectiveWorld
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json

from .audit import AuditTrail, ExpansionRecord
from .constraints import CandidateRestriction
from .dependencies import DependencyGraph, ObservationDependency, RuleDependency
from .domains import Domain
from .errors import ConstraintError, DomainError, EvidenceConflictError, RuleDependencyError
from .identity import AttributeAddress
from .resolution import ConditionRecord, JointResolution, QueryResult, ValueState, VariableResolution

_UNSET = object()


@dataclass(frozen=True)
class _Spec:
    address: AttributeAddress
    domain: Domain
    hard_value: object
    negative_values: tuple
    evidence_status: Status

    @property
    def hard(self):
        return self.hard_value is not _UNSET


class _ContextWorld:
    def __init__(self, context, assignment, reads):
        self._context = context
        self._assignment = assignment
        self._reads = reads

    def state(self):
        return self._context._runtime.state() if self._context._runtime is not None else self._context._world_state

    def clock(self):
        return self._context._runtime.clock() if self._context._runtime is not None else self._context._clock

    def _address(self, axis, subject):
        for address in self._context._specs:
            if address.attribute == axis and address.entity_id == subject and address.stage == "current":
                return address
        return AttributeAddress(subject, axis, stage="current", origin_id=self._context._origin_id)

    def effective(self, axis, subject):
        self._reads.append((axis, subject))
        address = self._address(axis, subject)
        spec = self._context._specs.get(address)
        if address in self._assignment:
            value = self._assignment[address]
        elif spec is not None and spec.hard:
            value = spec.hard_value
        else:
            value = self._context._runtime_value(axis, subject)
        status = spec.evidence_status if spec is not None else Status.UNKNOWN
        return EffectiveValue(
            axis, subject, value, "base" if value is not None else "analysis", None, (),
            status if value is None else Status.TRUE,
            "no-evidence" if value is None else "determined", (), value is None)

    def existence_of(self, entity_id):
        self._reads.append(("existence", entity_id))
        address = self._address("existence", entity_id)
        if address in self._assignment:
            value = self._assignment[address]
        else:
            spec = self._context._specs.get(address)
            value = spec.hard_value if spec is not None and spec.hard else self._context._existence_value(entity_id)
        if value is True:
            return Status.TRUE, (), "分析上下文确认存在"
        if value is False:
            return Status.FALSE, (), "分析上下文确认不存在"
        return Status.UNKNOWN, (), "分析上下文未确认存在"


class AnalysisContext:
    """一个历史内的候选条件分析；不可跨进程恢复，结果随 context_version 失效。"""

    def __init__(self, history_ref, *, runtime=None, world_state=None, rule_dependencies=(),
                 visibility_dependencies=(), origin_id="base"):
        if not isinstance(history_ref, str) or not history_ref:
            raise ValueError("history_ref 必须是非空字符串")
        self.history_ref = history_ref
        self._origin_id = origin_id
        self._runtime = runtime
        self._world_state = world_state if world_state is not None else (runtime.state() if runtime is not None else None)
        self._clock = runtime.clock() if runtime is not None else None
        self._specs: dict[AttributeAddress, _Spec] = {}
        self._assumptions: dict[AttributeAddress, object] = {}
        self._constraints: list = []
        self.dependency_graph = DependencyGraph()
        self._rule_dependencies = {rule.rule_id: rule for rule in rule_dependencies}
        self._visibility_dependencies = {item.rule_id: item for item in visibility_dependencies}
        self._audit = AuditTrail()
        self._version = 0

    @property
    def context_version(self):
        return self._version

    def _runtime_value(self, axis, subject):
        if self._runtime is None:
            attribute = self._world_state.attributes.get((axis, subject)) if self._world_state else None
            return attribute.value if attribute is not None else None
        value = EffectiveWorld(self._runtime).effective(axis, subject)
        return value.value

    def _existence_value(self, entity_id):
        if self._runtime is not None:
            status, _, _ = EffectiveWorld(self._runtime).existence_of(entity_id)
            return True if status is Status.TRUE else (False if status is Status.FALSE else None)
        return True if self._world_state is not None and entity_id in self._world_state.entities else None

    def _base_evidence(self, address):
        evidence = Status.UNKNOWN
        negative = []
        hard = _UNSET
        if self._world_state is not None:
            attribute = self._world_state.attributes.get((address.attribute, address.entity_id))
            if attribute is not None:
                evidence = attribute.status
                negative = [candidate.value for candidate in attribute.candidates
                            if candidate.negation and not candidate.support]
                if attribute.resolution in ("determined", "assertion-only") and attribute.value is not None:
                    hard = attribute.value
        return hard, tuple(negative), evidence

    def add_variable(self, address, domain: Domain, *, base_value=_UNSET, negative_values=None,
                     evidence_status=None):
        if not isinstance(address, AttributeAddress) or not isinstance(domain, Domain):
            raise DomainError("add_variable 需要 AttributeAddress 与 Domain")
        base_hard, base_negative, base_status = self._base_evidence(address)
        hard = base_hard if base_value is _UNSET else base_value
        negative = tuple(negative_values) if negative_values is not None else base_negative
        status = evidence_status or base_status
        self._specs[address] = _Spec(address, domain, hard, negative, status)
        self._version += 1
        return self

    def add_constraint(self, constraint):
        if not hasattr(constraint, "evaluate"):
            raise ConstraintError("约束必须提供 evaluate(assignment)")
        self._constraints.append(constraint)
        self._version += 1
        return self

    def constraints_satisfied(self, assignment) -> bool:
        return all(constraint.evaluate(assignment) for constraint in self._constraints
                   if set(constraint.variables) <= set(assignment))

    def assume(self, address, value):
        if address not in self._specs:
            raise DomainError(f"未注册的未决变量：{address!r}")
        spec = self._specs[address]
        if spec.evidence_status is Status.BOTH or spec.hard and spec.hard_value != value:
            raise EvidenceConflictError(f"假设 {value!r} 试图覆盖硬证据或 Both")
        if value in spec.negative_values:
            raise EvidenceConflictError(f"假设 {value!r} 与明确否定证据冲突")
        if spec.domain.complete and value not in spec.domain.values:
            raise DomainError(f"假设值 {value!r} 不在封闭值域内")
        self._assumptions[address] = value
        self._version += 1
        return self

    def update_rule_dependency(self, dependency: RuleDependency) -> None:
        self._rule_dependencies[dependency.rule_id] = dependency
        self._version += 1

    def rebind(self, history_ref: str) -> None:
        if not isinstance(history_ref, str) or not history_ref:
            raise ValueError("history_ref 必须是非空字符串")
        self.history_ref = history_ref
        self._version += 1

    def is_current(self, result) -> bool:
        return result.context_version == self._version and result.history_ref == self.history_ref

    def audit_records(self):
        return self._audit.records()

    def fork(self, history_ref) -> "AnalysisContext":
        child = AnalysisContext(history_ref, runtime=self._runtime, world_state=self._world_state,
                                rule_dependencies=self._rule_dependencies.values(),
                                visibility_dependencies=self._visibility_dependencies.values(),
                                origin_id=self._origin_id)
        child._specs = dict(self._specs)
        child._assumptions = dict(self._assumptions)
        child._constraints = list(self._constraints)
        for edge in self.dependency_graph.edges:
            child.dependency_graph.add_edge(edge.source, edge.target, kind=edge.kind,
                                            rule_id=edge.rule_id, version=edge.version)
        child._audit = self._audit.copy()
        child._version = 0
        return child

    def _values_for(self, spec):
        if spec.hard:
            return (spec.hard_value,)
        if spec.address in self._assumptions:
            return (self._assumptions[spec.address],)
        if not spec.domain.complete:
            return None
        return tuple(value for value in spec.domain.values if value not in spec.negative_values)

    def _relevant(self, initial) -> set[AttributeAddress]:
        relevant = set(initial)
        changed = True
        while changed:
            before = len(relevant)
            for constraint in self._constraints:
                if set(constraint.variables) & relevant:
                    relevant.update(constraint.variables)
            for edge in self.dependency_graph.edges:
                if edge.source in relevant:
                    relevant.add(edge.target)
                if edge.target in relevant:
                    relevant.add(edge.source)
            changed = len(relevant) != before
        return set(address for address in relevant if address in self._specs)

    def _deferred_addresses(self):
        return {address for address, spec in self._specs.items()
                if not spec.hard and address not in self._assumptions and spec.evidence_status is not Status.BOTH}

    def _enumerate_rows(self, relevant, budget=None):
        branch_values = {}
        fixed = {}
        unresolved = []
        for address in sorted(relevant, key=lambda a: a.key()):
            spec = self._specs[address]
            values = self._values_for(spec)
            if values is None:
                unresolved.append(address)
            elif address in self._deferred_addresses() and spec.evidence_status is not Status.BOTH:
                branch_values[address] = values
            else:
                fixed[address] = values[0] if values else None
        if unresolved:
            return None, tuple(unresolved), {}, 0
        keys = sorted(branch_values, key=lambda a: a.key())
        total = math.prod(len(branch_values[key]) for key in keys) if keys else 1
        iterator = product(*(branch_values[key] for key in keys)) if keys else iter(((),))
        combos = islice(iterator, budget) if budget is not None else iterator
        rows = []
        for combo in combos:
            assignment = dict(fixed)
            assignment.update(zip(keys, combo))
            rows.append((assignment, {key: assignment[key] for key in branch_values}))
        return rows, (), branch_values, total

    def _constraint_result(self, rows):
        passing = []
        excluded = 0
        for assignment, fixed in rows:
            if self.constraints_satisfied(assignment):
                passing.append((assignment, fixed))
            else:
                excluded += 1
        return passing, excluded

    def resolve(self, address: AttributeAddress) -> VariableResolution:
        if address not in self._specs:
            raise DomainError(f"未注册的变量：{address!r}")
        spec = self._specs[address]
        if spec.evidence_status is Status.BOTH:
            return VariableResolution(address, ValueState.BOTH, (), Status.BOTH, spec.domain.complete, "PR01 Both 证据冲突")
        if spec.hard:
            return VariableResolution(address, ValueState.RESOLVED, (spec.hard_value,), Status.TRUE, True, "基础硬证据")
        if not spec.domain.complete:
            return VariableResolution(address, ValueState.DEFERRED, (), spec.evidence_status, False, "开放未知值域未封闭")
        relevant = self._relevant({address})
        rows, unresolved, _, _ = self._enumerate_rows(relevant)
        if rows is None:
            return VariableResolution(address, ValueState.UNSUPPORTED, (), spec.evidence_status, False, "开放值域不能有限枚举")
        passing, _ = self._constraint_result(rows)
        values = tuple(sorted({assignment[address] for assignment, _ in passing if address in assignment},
                              key=lambda value: canonical_json(value)))
        if not values:
            return VariableResolution(address, ValueState.UNSATISFIABLE, (), spec.evidence_status, True, "约束下无相容候选")
        state = ValueState.RESOLVED if len(values) == 1 else ValueState.DEFERRED
        return VariableResolution(address, state, values, spec.evidence_status, True, "")

    def resolve_joint(self, addresses, *, budget=None) -> JointResolution:
        relevant = self._relevant(set(addresses))
        rows, unresolved, _, total = self._enumerate_rows(relevant, budget)
        if rows is None:
            return JointResolution(ValueState.UNSUPPORTED, (), tuple(unresolved), False, "开放值域不能有限枚举")
        passing, _ = self._constraint_result(rows)
        if budget is not None and total > budget:
            return JointResolution(ValueState.BUDGET_EXHAUSTED,
                                   tuple({a: assignment[a] for a in addresses} for assignment, _ in passing),
                                   tuple(unresolved), False, "预算不足")
        combinations = tuple({address: assignment[address] for address in addresses} for assignment, _ in passing)
        if not combinations:
            return JointResolution(ValueState.UNSATISFIABLE, (), tuple(unresolved), True, "联合约束无可行解")
        return JointResolution(ValueState.RESOLVED, combinations, tuple(unresolved), True, "")

    def _event_outcome(self, rule, proposal, assignment, include_observation=False, visibility=None, reads=None) -> dict:
        world = _ContextWorld(self, assignment, reads if reads is not None else [])
        conditions = [*rule.check_inputs(proposal), *rule.preconditions(proposal, world)]
        values = [condition.status for condition in conditions]
        if Status.FALSE in values:
            legal, verdict = False, "Rejected"
        elif Status.BOTH in values:
            legal, verdict = None, "Conflict"
        elif Status.UNKNOWN in values:
            legal, verdict = None, "Unresolved"
        else:
            legal, verdict = True, "Valid"
        effects = tuple((effect.axis, effect.subject, effect.value) for effect in rule.effects(proposal, world)) if legal is True else ()
        observations = {}
        if include_observation:
            for vis, observer in visibility or ():
                candidates = vis.candidate_receivers(proposal)
                observer_loc = world.effective("location", observer).value if observer in candidates else None
                observations[observer] = bool(legal is True and observer in candidates and vis.allows_receiver(proposal, observer_loc))
        return {
            "legal": legal, "verdict": verdict,
            "conditions": {f"{index}:{condition.name}": condition.status.value for index, condition in enumerate(conditions)},
            "exclusions": [f"{index}:{condition.name}" for index, condition in enumerate(conditions)
                           if condition.status is not Status.TRUE],
            "effects": [list(effect) for effect in effects], "observations": observations,
        }

    def _initial_event_variables(self, dependency, proposal) -> set:
        subjects = {proposal.actor, *proposal.objects, proposal.location}
        subjects.update(value for _, value in proposal.participants)
        subjects.discard(None)
        relevant = {address for address in self._specs
                    if address.attribute in dependency.read_axes and address.entity_id in subjects}
        relevant.update(address for address in self._specs
                        if address.attribute == "existence" and address.entity_id in subjects)
        relevant.update(dependency.extra_addresses)
        return relevant

    def evaluate_event(self, rule, proposal, *, dependency=None, budget=None, trigger="event") -> QueryResult:
        return self._run_event(rule, proposal, dependency=dependency, budget=budget,
                               trigger=trigger, visibility=None)

    def evaluate_observation(self, visibility_rule, event_rule, proposal, observers, *,
                             event_dependency=None, budget=None, trigger="observation") -> QueryResult:
        return self._run_event(event_rule, proposal, dependency=event_dependency, budget=budget,
                               trigger=trigger, visibility=(visibility_rule, tuple(observers)))

    def _run_event(self, rule, proposal, *, dependency, budget, trigger, visibility) -> QueryResult:
        dep = dependency or self._rule_dependencies.get(rule.rule_id)
        if dep is None:
            dep = RuleDependency.from_event_rule(rule)
        reads = []
        initial = self._initial_event_variables(dep, proposal)
        if visibility is not None:
            vis, observers = visibility
            for observer in observers:
                initial.add(AttributeAddress(observer, "location"))
            for observer in vis.candidate_receivers(proposal):
                initial.add(AttributeAddress(observer, "location"))
        relevant = self._relevant(initial)
        base_fields = dict(history_ref=self.history_ref, context_version=self._version, trigger=trigger,
                           rule_id=rule.rule_id, rule_version=rule.version, records=(), unresolved=0,
                           unresolved_addresses=tuple(sorted(relevant, key=lambda a: a.key())),
                           expanded_addresses=(), original_variables=len(self._specs),
                           expanded_variables=0, complete_worlds=self._complete_worlds(),
                           condition_records=0, evaluation_calls=0, variable_reads=0,
                           unresolved_combinations=0, excluded_count=0, dedup_baseline=0)
        if not dep.complete:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               reason="规则依赖范围未完整声明，不能宣称其他变量无关", **base_fields)
        cycles = [cycle for cycle in self.dependency_graph.cycles() if set(cycle) & relevant]
        if cycles:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               reason="相关变量存在同刻循环依赖定义", **base_fields)
        rows, unresolved_open, branch_values, total = self._enumerate_rows(relevant, budget)
        if rows is None:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               reason="相关开放值域不能按有限候选枚举", **base_fields)
        passing, excluded = self._constraint_result(rows)
        records = []
        for assignment, fixed in passing:
            outcome = self._event_outcome(rule, proposal, assignment, visibility is not None,
                                          [(visibility[0], observer) for observer in visibility[1]] if visibility else None,
                                          reads)
            records.append(ConditionRecord(fixed, outcome, rule.version, self.history_ref))
        budget_hit = budget is not None and total > budget
        if budget_hit:
            state, coverage, reason = ValueState.BUDGET_EXHAUSTED, False, "探索预算不足，未枚举组合不作排除"
        elif not passing:
            state, coverage, reason = ValueState.UNSATISFIABLE, True, "有限约束无可行赋值"
        else:
            state, coverage, reason = ValueState.RESOLVED, True, ""
        deferred = self._deferred_addresses() - set(branch_values)
        unresolved_addresses = tuple(sorted(deferred, key=lambda a: a.key()))
        expanded_used = set()
        for _, fixed in rows:
            expanded_used.update(fixed)
        dedup = self._dedup_baseline(rule, proposal, visibility)
        self._audit.add(ExpansionRecord(tuple(sorted(expanded_used, key=lambda a: a.key())), trigger,
            "lazy-context", self.history_ref, rule.rule_id, rule.version,
            all(spec.domain.complete for spec in self._specs.values()), reason))
        return QueryResult(value_state=state, coverage_complete=coverage, records=tuple(records),
                           unresolved=len(deferred), unresolved_addresses=unresolved_addresses,
                           expanded_addresses=tuple(sorted(expanded_used, key=lambda a: a.key())),
                           original_variables=len(self._specs), expanded_variables=len(expanded_used),
                           complete_worlds=self._complete_worlds(), condition_records=len(records),
                           evaluation_calls=len(rows), variable_reads=len(reads),
                           unresolved_combinations=max(0, total - len(rows)) if budget_hit else 0,
                           excluded_count=excluded, dedup_baseline=dedup, history_ref=self.history_ref,
                           context_version=self._version, trigger=trigger, rule_id=rule.rule_id,
                           rule_version=rule.version, reason=reason)

    def _complete_worlds(self):
        total = 1
        for spec in self._specs.values():
            if not spec.domain.complete:
                return None
            total *= max(1, len(self._values_for(spec) or ()))
        return total

    def _dedup_baseline(self, rule, proposal, visibility) -> int:
        rows, unresolved, _, _ = self._enumerate_rows(set(self._specs))
        if rows is None:
            return 0
        passing, _ = self._constraint_result(rows)
        outcomes = set()
        for assignment, _ in passing:
            outcome = self._event_outcome(rule, proposal, assignment, visibility is not None,
                                          [(visibility[0], observer) for observer in visibility[1]] if visibility else None,
                                          [])
            outcomes.add(content_fingerprint(canonical_json(outcome)))
        return len(outcomes)
