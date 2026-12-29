"""分支内独立的因果分析与延迟实例化上下文；不提交正式世界状态。"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice, product
import math
import uuid

from simulation import Status
from simulation.execution import ExecutionEngine
from simulation.execution.effective import EffectiveValue, EffectiveWorld

from .audit import AuditTrail, ExpansionRecord
from .dependencies import DependencyGraph, RuleDependency
from .domains import Domain
from .errors import ConstraintError, DomainError, EvidenceConflictError
from .identity import AttributeAddress
from .resolution import ConditionRecord, JointResolution, QueryResult, ValueState, VariableResolution

_UNSET = object()


@dataclass(frozen=True)
class BaselineReport:
    complete_worlds: int
    compatible_worlds: int
    dedup_count: int
    evaluation_calls: int


@dataclass(frozen=True)
class _Spec:
    address: AttributeAddress
    domain: Domain
    explicit_hard: object
    negative_values: tuple
    evidence_status: Status


class _ContextWorld:
    def __init__(self, context, assignment, reads, stage="current"):
        self._context = context
        self._assignment = assignment
        self._read_list = reads
        self._stage = stage

    @property
    def reads(self):
        return tuple(self._read_list)

    def state(self):
        return self._context._runtime.state() if self._context._runtime is not None else self._context._world_state

    def clock(self):
        return self._context._runtime.clock() if self._context._runtime is not None else self._context._clock

    def _address(self, axis, subject):
        candidates = [address for address in self._context._specs
                      if address.attribute == axis and address.entity_id == subject and address.stage == self._stage]
        if not candidates:
            return AttributeAddress(subject, axis, stage=self._stage, origin_id=self._context._origin_id)
        preferred = [a for a in candidates if a.origin_id == self._context._origin_id]
        return sorted(preferred or candidates, key=lambda a: a.key())[0]

    def effective(self, axis, subject):
        self._read_list.append((axis, subject))
        address = self._address(axis, subject)
        spec = self._context._specs.get(address)
        if spec is not None:
            hard, _, status = self._context._evidence_for(spec)
            if status is Status.BOTH:
                return EffectiveValue(axis, subject, None, "analysis", None, (), Status.BOTH, "conflict", (), True)
            value = self._assignment[address] if address in self._assignment else (
                hard if hard is not _UNSET else None)
            return EffectiveValue(axis, subject, value, "base" if value is not None else "analysis", None, (),
                                  status if value is None else Status.TRUE,
                                  "no-evidence" if value is None else "determined", (), value is None)
        if self._context._runtime is not None:
            return EffectiveWorld(self._context._runtime).effective(axis, subject)
        value = self._context._runtime_value(axis, subject)
        return EffectiveValue(axis, subject, value, "base", None, (), Status.TRUE if value is not None else Status.UNKNOWN,
                              "determined" if value is not None else "no-evidence", (), value is None)

    def existence_of(self, entity_id):
        self._read_list.append(("existence", entity_id))
        address = self._address("existence", entity_id)
        spec = self._context._specs.get(address)
        if spec is not None:
            _, _, status = self._context._evidence_for(spec)
            if status is Status.BOTH:
                return Status.BOTH, (), "分析上下文存在证据冲突"
            value = self._assignment.get(address, spec.explicit_hard if spec.explicit_hard is not _UNSET else None)
        else:
            value = self._context._existence_value(entity_id)
        if value is True:
            return Status.TRUE, (), "分析上下文确认存在"
        if value is False:
            return Status.FALSE, (), "分析上下文确认不存在"
        return Status.UNKNOWN, (), "分析上下文未确认存在"


class AnalysisContext:
    """一个历史内的候选条件分析；不可跨进程恢复，结果绑定运行时与上下文版本。"""

    def __init__(self, history_ref, *, runtime=None, world_state=None, rule_dependencies=(),
                 visibility_dependencies=(), origin_id="base"):
        if not isinstance(history_ref, str) or not history_ref:
            raise ValueError("history_ref 必须是非空字符串")
        self.history_ref = history_ref
        self._context_id = uuid.uuid4().hex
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
        self._engines = {}
        self._version = 0

    @property
    def context_version(self):
        return self._version

    def _runtime_value(self, axis, subject):
        if self._runtime is not None:
            return EffectiveWorld(self._runtime).effective(axis, subject).value
        attribute = self._world_state.attributes.get((axis, subject)) if self._world_state is not None else None
        return attribute.value if attribute is not None else None

    def _has_runtime_value(self, address):
        if self._runtime is None or address.stage != "current":
            return False
        return self._runtime_value(address.attribute, address.entity_id) is not None

    def _existence_value(self, entity_id):
        if self._runtime is not None:
            status, _, _ = EffectiveWorld(self._runtime).existence_of(entity_id)
            return True if status is Status.TRUE else (False if status is Status.FALSE else None)
        return True if self._world_state is not None and entity_id in self._world_state.entities else None

    def _evidence_for(self, spec):
        evidence = spec.evidence_status
        negative = list(spec.negative_values)
        hard = spec.explicit_hard
        if self._world_state is not None:
            attribute = self._world_state.attributes.get((spec.address.attribute, spec.address.entity_id))
            if attribute is not None:
                if attribute.status is Status.BOTH:
                    evidence = Status.BOTH
                elif evidence is not Status.BOTH and evidence is Status.UNKNOWN:
                    evidence = attribute.status
                negative.extend(c.value for c in attribute.candidates if c.negation and not c.support)
                if attribute.resolution in ("determined", "assertion-only") and attribute.value is not None and hard is _UNSET:
                    hard = attribute.value
        if self._runtime is not None and spec.address.stage == "current" and spec.address.attribute != "existence":
            current = EffectiveWorld(self._runtime).effective(spec.address.attribute, spec.address.entity_id)
            if current.base_status is Status.BOTH:
                evidence = Status.BOTH
            if current.value is not None and current.source in ("event", "base", "base-assertion"):
                hard = current.value
        unique_negative = tuple(dict.fromkeys(negative))
        return hard, unique_negative, evidence

    def add_variable(self, address, domain: Domain, *, base_value=_UNSET, negative_values=None,
                     evidence_status=None):
        if not isinstance(address, AttributeAddress) or not isinstance(domain, Domain):
            raise DomainError("add_variable 需要 AttributeAddress 与 Domain")
        if base_value is not _UNSET and domain.complete and base_value not in domain.values:
            raise DomainError("base_value 不在声明的封闭值域内")
        spec = _Spec(address, domain, base_value,
                     tuple(negative_values) if negative_values is not None else (), evidence_status or Status.UNKNOWN)
        hard, negative, status = self._evidence_for(spec)
        if base_value is not _UNSET and ((status is Status.BOTH) or (hard is not _UNSET and hard != base_value)
                                       or (base_value in negative)):
            raise EvidenceConflictError("显式 base_value 不能覆盖 PR01 硬证据、明确否定或 Both")
        self._specs[address] = spec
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
        hard, negative, status = self._evidence_for(spec)
        if status is Status.BOTH or (hard is not _UNSET and hard != value) or value in negative:
            raise EvidenceConflictError("假设试图覆盖硬证据、明确否定或 Both")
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
        self._context_id = uuid.uuid4().hex
        self._version += 1

    def _runtime_token(self):
        if self._runtime is None:
            return ()
        clock = self._runtime.clock()
        return (self._runtime.state_version, self._runtime.execution_count(),
                clock.now, clock.known_horizon, clock.anchor)

    def is_current(self, result) -> bool:
        return (result.context_id == self._context_id and result.context_version == self._version and
                result.history_ref == self.history_ref and result.runtime_token == self._runtime_token() and
                result.dependency_version == self.dependency_graph.version)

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
        hard, negative, status = self._evidence_for(spec)
        if status is Status.BOTH:
            return None
        if hard is not _UNSET:
            return (hard,)
        if spec.address in self._assumptions:
            return (self._assumptions[spec.address],)
        if not spec.domain.complete:
            return None
        return tuple(value for value in spec.domain.values if value not in negative)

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
        return {address for address in relevant if address in self._specs}

    def _deferred_addresses(self):
        return {address for address, spec in self._specs.items()
                if self._evidence_for(spec)[0] is _UNSET and address not in self._assumptions and
                self._evidence_for(spec)[2] is not Status.BOTH}

    def _enumerate_rows(self, relevant, budget=None):
        branch_values = {}
        fixed_values = {}
        open_unresolved = []
        for address in sorted(relevant, key=lambda a: a.key()):
            spec = self._specs[address]
            _, _, status = self._evidence_for(spec)
            if status is Status.BOTH:
                fixed_values[address] = None
                continue
            values = self._values_for(spec)
            if values is None:
                open_unresolved.append(address)
            elif address in self._deferred_addresses():
                branch_values[address] = values
            else:
                fixed_values[address] = values[0] if values else None
        if open_unresolved:
            return None, tuple(open_unresolved), {}, 0, {}
        keys = sorted(branch_values, key=lambda a: a.key())
        total = math.prod(len(branch_values[key]) for key in keys) if keys else 1
        iterator = product(*(branch_values[key] for key in keys)) if keys else iter(((),))
        combos = islice(iterator, budget) if budget is not None else iterator
        rows = []
        assumptions = {address: assignment_value for address, assignment_value in self._assumptions.items()
                       if address in relevant}
        for combo in combos:
            assignment = dict(fixed_values)
            assignment.update(zip(keys, combo))
            report_fixed = dict(assumptions)
            report_fixed.update(zip(keys, combo))
            rows.append((assignment, report_fixed))
        return rows, (), branch_values, total, fixed_values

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
        hard, _, status = self._evidence_for(spec)
        if status is Status.BOTH:
            return VariableResolution(address, ValueState.BOTH, (), Status.BOTH, spec.domain.complete, "PR01 Both 证据冲突")
        if hard is not _UNSET:
            return VariableResolution(address, ValueState.RESOLVED, (hard,), Status.TRUE, True, "有效运行时或基础硬证据")
        if not spec.domain.complete:
            return VariableResolution(address, ValueState.DEFERRED, (), status, False, "开放未知值域未封闭")
        relevant = self._relevant({address})
        rows, unresolved, _, _, _ = self._enumerate_rows(relevant)
        if rows is None:
            return VariableResolution(address, ValueState.UNSUPPORTED, (), status, False, "开放值域不能有限枚举")
        passing, _ = self._constraint_result(rows)
        values = tuple(sorted({assignment[address] for assignment, _ in passing if address in assignment},
                              key=lambda value: __import__("simulation.runtime.serde", fromlist=["canonical_json"]).canonical_json(value)))
        if not values:
            return VariableResolution(address, ValueState.UNSATISFIABLE, (), status, True, "约束下无相容候选")
        state = ValueState.RESOLVED if len(values) == 1 else ValueState.DEFERRED
        return VariableResolution(address, state, values, status, True, "")

    def resolve_joint(self, addresses, *, budget=None) -> JointResolution:
        relevant = self._relevant(set(addresses))
        if any(self._evidence_for(self._specs[address])[2] is Status.BOTH for address in relevant):
            return JointResolution(ValueState.BOTH, (), tuple(sorted(relevant, key=lambda a: a.key())), False, "相关变量含 Both 证据")
        rows, unresolved, _, total, _ = self._enumerate_rows(relevant, budget)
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

    def _engine(self, rule):
        key = (rule.rule_id, rule.version, rule.event_type)
        if key not in self._engines:
            self._engines[key] = ExecutionEngine(self._runtime, rules=[rule])
        return self._engines[key]

    def _event_outcome(self, rule, proposal, assignment, include_observation=False, visibility=None, reads=None,
                       stage="current") -> dict:
        read_list = reads if reads is not None else []
        world = _ContextWorld(self, assignment, read_list, stage=stage)
        vr = self._engine(rule).validate(proposal, world=world)
        legal = True if vr.verdict == "valid" else (False if vr.verdict == "rejected" else None)
        effects = tuple((effect.axis, effect.subject, effect.value) for effect in rule.effects(proposal, world)) if vr.verdict == "valid" else ()
        observations = {}
        if include_observation and visibility is not None:
            vis_rule = visibility[0]
            for observer in visibility[1]:
                candidates = vis_rule.candidate_receivers(proposal)
                observer_loc = world.effective("location", observer).value if observer in candidates else None
                observations[observer] = (None if legal is None else
                    bool(legal is True and observer in candidates and vis_rule.allows_receiver(proposal, observer_loc)))
        return {
            "legal": legal, "verdict": vr.verdict, "overall": vr.overall.value,
            "conditions": [[condition.name, condition.status.value] for condition in vr.conditions],
            "exclusions": [[condition.name, condition.status.value] for condition in vr.conditions
                           if condition.required and condition.status is not Status.TRUE],
            "effects": [list(effect) for effect in effects],
            "observations": observations,
        }

    def _initial_event_variables(self, dependency, proposal, stage="current") -> set:
        subjects = {proposal.actor, *proposal.objects, proposal.location}
        subjects.update(value for _, value in proposal.participants)
        subjects.discard(None)
        relevant = {address for address in self._specs if address.stage == stage and
                    address.attribute in dependency.read_axes and address.entity_id in subjects}
        relevant.update(address for address in self._specs if address.stage == stage and
                        address.attribute == "existence" and address.entity_id in subjects)
        relevant.update(dependency.extra_addresses)
        return relevant

    def _base_fields(self, rule, trigger, relevant, coverage_reason="") -> dict:
        return dict(history_ref=self.history_ref, context_version=self._version, trigger=trigger,
                    rule_id=rule.rule_id, rule_version=rule.version, records=(), unresolved=0,
                    unresolved_addresses=tuple(sorted(relevant, key=lambda a: a.key())), expanded_addresses=(),
                    original_variables=len(self._specs), expanded_variables=0, complete_worlds=self._complete_worlds(),
                    condition_records=0, evaluation_calls=0, variable_reads=0, unresolved_combinations=0,
                    excluded_count=0, dedup_baseline=None, context_id=self._context_id,
                    runtime_token=self._runtime_token(), dependency_version=self.dependency_graph.version)

    def evaluate_event(self, rule, proposal, *, dependency=None, budget=None, trigger="event", stage="current") -> QueryResult:
        return self._run_event(rule, proposal, dependency=dependency, budget=budget, trigger=trigger, visibility=None, stage=stage)

    def evaluate_observation(self, visibility_rule, event_rule, proposal, observers, *,
                             event_dependency=None, budget=None, trigger="observation", stage="current") -> QueryResult:
        return self._run_event(event_rule, proposal, dependency=event_dependency, budget=budget,
                               trigger=trigger, visibility=(visibility_rule, tuple(observers)), stage=stage)

    def _run_event(self, rule, proposal, *, dependency, budget, trigger, visibility, stage) -> QueryResult:
        dep = dependency or self._rule_dependencies.get(rule.rule_id) or RuleDependency.from_event_rule(rule)
        initial = self._initial_event_variables(dep, proposal, stage)
        if visibility is not None:
            vis, observers = visibility
            targets = set(observers) | set(vis.candidate_receivers(proposal))
            initial.update(address for address in self._specs if address.stage == stage and
                           address.attribute == "location" and address.entity_id in targets)
        relevant = self._relevant(initial)
        fields = self._base_fields(rule, trigger, relevant)
        invalid_reason = None
        if dep.rule_id != rule.rule_id or dep.version != rule.version or dep.event_type != rule.event_type:
            invalid_reason = "规则依赖的 rule_id、版本或 event_type 与实际规则不符"
        elif visibility is not None and (visibility[0].event_type != proposal.event_type or
                (visibility[0].rule_id in self._visibility_dependencies and
                 visibility[0].version != self._visibility_dependencies[visibility[0].rule_id].version)):
            invalid_reason = "观察规则与事件类型或声明版本不符"
        elif not dep.complete:
            invalid_reason = "规则依赖范围未完整声明，不能宣称其他变量无关"
        if invalid_reason:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               reason=invalid_reason, **fields)
        cycles = [cycle for cycle in self.dependency_graph.cycles() if set(cycle) & relevant]
        if cycles:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               reason="相关变量存在同刻循环依赖定义", **fields)
        rows, unresolved_open, branch_values, total, _ = self._enumerate_rows(relevant, budget)
        if rows is None:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               reason="相关开放值域不能按有限候选枚举", **fields)
        global_state, global_checks = self._global_consistency(budget)
        passing, excluded = self._constraint_result(rows)
        reads = []
        records = []
        if not global_state == "no-global-compatible":
            for assignment, fixed in passing:
                outcome = self._event_outcome(rule, proposal, assignment, visibility is not None,
                                              visibility if visibility else None, reads, stage)
                records.append(ConditionRecord(fixed, outcome, rule.version, self.history_ref,
                    context_id=self._context_id, assumptions=tuple(self._assumptions.items())))
        budget_hit = budget is not None and total > budget
        local_complete = not budget_hit
        if budget_hit:
            state, coverage, reason = ValueState.BUDGET_EXHAUSTED, False, "探索预算不足，未枚举组合不作排除"
        elif global_state == "no-global-compatible":
            state, coverage, reason = ValueState.UNSATISFIABLE, False, "其他约束不存在全局相容补全"
            records = []
        elif global_state == "unverified":
            state, coverage, reason = ValueState.UNSUPPORTED, False, "全局相容性未验证"
            records = []
        elif not passing:
            state, coverage, reason = ValueState.UNSATISFIABLE, True, "相关约束无可行赋值"
        else:
            all_conflict = bool(records) and all(record.outcome["verdict"] == "conflict" for record in records)
            state = ValueState.BOTH if all_conflict else ValueState.RESOLVED
            coverage = True
            reason = "相关变量含 Both 证据，保留冲突" if all_conflict else ""
        deferred = self._deferred_addresses() - set(branch_values)
        unresolved_addresses = tuple(sorted(deferred, key=lambda a: a.key()))
        expanded_used = set(branch_values)
        self._audit.add(ExpansionRecord(tuple(sorted(expanded_used, key=lambda a: a.key())), trigger,
            "lazy-context", self.history_ref, rule.rule_id, rule.version,
            all(spec.domain.complete for spec in self._specs.values()), reason))
        return QueryResult(value_state=state, coverage_complete=coverage, records=tuple(records),
                           unresolved=len(deferred), unresolved_addresses=unresolved_addresses,
                           expanded_addresses=tuple(sorted(expanded_used, key=lambda a: a.key())),
                           original_variables=len(self._specs), expanded_variables=len(expanded_used),
                           complete_worlds=self._complete_worlds(), condition_records=len(records),
                           evaluation_calls=len(records), variable_reads=len(reads),
                           unresolved_combinations=max(0, total - len(rows)) if budget_hit else 0,
                           excluded_count=excluded, dedup_baseline=None, history_ref=self.history_ref, context_version=self._version,
                           trigger=trigger, rule_id=rule.rule_id, rule_version=rule.version, reason=reason,
                           combination_enumerations=len(rows), event_evaluations=len(records),
                           global_constraint_checks=global_checks, local_coverage_complete=local_complete,
                           global_consistency=global_state, **{key: value for key, value in fields.items()
                               if key not in {"history_ref", "context_version", "trigger", "rule_id", "rule_version",
                                              "records", "unresolved", "unresolved_addresses", "expanded_addresses",
                                              "original_variables", "expanded_variables", "complete_worlds",
                                              "condition_records", "evaluation_calls", "variable_reads",
                                              "unresolved_combinations", "excluded_count", "dedup_baseline"}})

    def _complete_worlds(self):
        total = 1
        for spec in self._specs.values():
            if spec.domain.complete is False and self._values_for(spec) is None and self._evidence_for(spec)[2] is not Status.BOTH:
                return None
            values = self._values_for(spec)
            total *= max(1, len(values or ()))
        return total

    def _global_consistency(self, budget):
        variables = set().union(*(set(c.variables) for c in self._constraints)) if self._constraints else set()
        if not variables:
            return "global-compatible", 0
        if not variables <= set(self._specs):
            return "unverified", 0
        values_map = {}
        for address in sorted(variables, key=lambda a: a.key()):
            if self._evidence_for(self._specs[address])[2] is Status.BOTH:
                return "unverified", 0
            values = self._values_for(self._specs[address])
            if values is None:
                return "unverified", 0
            values_map[address] = values
        keys = sorted(values_map, key=lambda a: a.key())
        total = math.prod(len(values_map[key]) for key in keys) if keys else 1
        if total == 0:
            return "no-global-compatible", 0
        if budget is not None and budget < total:
            return "unverified", 0
        combos = product(*(values_map[key] for key in keys)) if keys else iter(((),))
        checks = 0
        for combo in combos:
            checks += 1
            assignment = dict(zip(keys, combo))
            if self.constraints_satisfied(assignment):
                return "global-compatible", checks
        return "no-global-compatible", checks

    def matches(self, record: ConditionRecord, world_assignment) -> bool:
        if record.context_id != self._context_id or record.history_ref != self.history_ref:
            return False
        normalized = {}
        for key, value in world_assignment.items():
            if isinstance(key, AttributeAddress):
                normalized[key] = value
            elif isinstance(key, tuple) and len(key) == 2:
                candidates = [address for address in self._specs
                              if address.attribute == key[0] and address.entity_id == key[1]]
                if candidates:
                    normalized[sorted(candidates, key=lambda a: a.key())[0]] = value
        for address, expected in record.fixed.items():
            if address not in normalized or normalized[address] != expected:
                return False
        for address, expected in record.assumptions:
            if address not in normalized or normalized[address] != expected:
                return False
        constraint_vars = set().union(*(set(c.variables) for c in self._constraints)) if self._constraints else set()
        if constraint_vars <= set(normalized) and not self.constraints_satisfied(normalized):
            return False
        return True

    def full_expansion_baseline(self, rule, proposal, *, visibility=None) -> BaselineReport:
        rows, unresolved, _, total, _ = self._enumerate_rows(set(self._specs))
        if rows is None:
            return BaselineReport(0, 0, 0, 0)
        passing, _ = self._constraint_result(rows)
        outcomes = set()
        for assignment, _ in passing:
            outcome = self._event_outcome(rule, proposal, assignment, visibility is not None,
                                          visibility, [])
            outcomes.add(__import__("simulation.runtime.serde", fromlist=["canonical_json"]).canonical_json(outcome))
        return BaselineReport(self._complete_worlds() or 0, len(passing), len(outcomes), len(passing))
