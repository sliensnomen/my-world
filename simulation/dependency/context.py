"""分支内独立的因果分析与延迟实例化上下文；不提交正式世界状态。"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice, product
import math
import uuid

from simulation import Status
from simulation.execution import ExecutionEngine
from simulation.execution.effective import EffectiveValue, EffectiveWorld
from simulation.execution.rule_identity import rule_impl_signature

from .audit import AuditTrail, ExpansionRecord
from .dependencies import DependencyGraph, RuleDependency
from .domains import Domain
from .errors import ConstraintError, DomainError, EvidenceConflictError
from .identity import AttributeAddress
from .merge import EvidenceMerger
from .resolution import ConditionRecord, JointResolution, QueryResult, ValueState, VariableResolution

_UNSET = object()


def _visibility_needs_location(vis_rule) -> bool:
    return bool(getattr(vis_rule, "require_same_location", False) or
                getattr(vis_rule, "receiver_mode", None) == "at_location")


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
    domain_token: tuple = ()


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
        return AttributeAddress(subject, axis, stage=self._stage, origin_id=self._context._origin_id)

    def effective(self, axis, subject):
        self._read_list.append((axis, subject))
        address = self._address(axis, subject)
        spec = self._context._specs.get(address)
        if spec is not None:
            merged = self._context.merger.merge(spec, self._assignment)
            return merged.to_effective_value(axis, subject)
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
            merged = self._context.merger.merge(spec, self._assignment)
            if merged.value_state == ValueState.BOTH or merged.evidence_status is Status.BOTH:
                return Status.BOTH, (), "分析上下文存在证据冲突"
            if merged.value is True:
                return Status.TRUE, (), "分析上下文确认存在"
            if merged.value is False:
                return Status.FALSE, (), "分析上下文确认不存在"
            if self._context._runtime is not None and address.stage == "current":
                return EffectiveWorld(self._context._runtime).existence_of(entity_id)
            return Status.UNKNOWN, (), "分析上下文未确认存在"
        if self._context._runtime is not None:
            return EffectiveWorld(self._context._runtime).existence_of(entity_id)
        value = self._context._existence_value(entity_id)
        if value is True:
            return Status.TRUE, (), "基础世界确认存在"
        if value is False:
            return Status.FALSE, (), "基础世界确认不存在"
        return Status.UNKNOWN, (), "基础世界未确认存在"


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
        self._assumption_tokens: dict[AttributeAddress, tuple] = {}
        self._constraints: list = []
        self.dependency_graph = DependencyGraph()
        self._rule_dependencies = {rule.rule_id: rule for rule in rule_dependencies}
        self._visibility_dependencies = {item.rule_id: item for item in visibility_dependencies}
        self._audit = AuditTrail()
        self._merger = EvidenceMerger(self, _UNSET)
        self._engines = {}
        self._canonical_rules = {}
        self._version = 0

    @property
    def merger(self):
        return self._merger

    @property
    def context_version(self):
        return self._version

    def _runtime_value(self, axis, subject):
        if self._runtime is not None:
            return EffectiveWorld(self._runtime).effective(axis, subject).value
        attribute = self._world_state.attributes.get((axis, subject)) if self._world_state is not None else None
        return attribute.value if attribute is not None else None

    def _existence_value(self, entity_id):
        if self._runtime is not None:
            status, _, _ = EffectiveWorld(self._runtime).existence_of(entity_id)
            return True if status is Status.TRUE else (False if status is Status.FALSE else None)
        return True if self._world_state is not None and entity_id in self._world_state.entities else None

    def _evidence_for(self, spec):
        hard, negative, status, _ = self._merger.base_facts(spec)
        return hard, negative, status

    def _active_assumptions(self) -> dict[AttributeAddress, object]:
        token = self._runtime_token()
        return {address: value for address, value in self._assumptions.items()
                if self._assumption_tokens.get(address) == token}

    def add_variable(self, address, domain: Domain, *, base_value=_UNSET, negative_values=None,
                     evidence_status=None):
        if not isinstance(address, AttributeAddress) or not isinstance(domain, Domain):
            raise DomainError("add_variable 需要 AttributeAddress 与 Domain")
        if base_value is not _UNSET and domain.complete and base_value not in domain.values:
            raise DomainError("base_value 不在声明的封闭值域内")
        spec = _Spec(address, domain, base_value,
                     tuple(negative_values) if negative_values is not None else (),
                     evidence_status or Status.UNKNOWN, self._runtime_token())
        hard, negative, status = self._evidence_for(spec)
        if base_value is not _UNSET and ((status is Status.BOTH) or (hard is not _UNSET and hard != base_value)
                                       or (base_value in negative)):
            raise EvidenceConflictError("显式 base_value 不能覆盖 PR01/PR03 硬证据、明确否定、存在性 False 或 Both")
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

    def _constraints_partial_ok(self, assignment) -> bool:
        return self.constraints_satisfied(assignment)

    def assume(self, address, value):
        if address not in self._specs:
            raise DomainError(f"未注册的未决变量：{address!r}")
        spec = self._specs[address]
        hard, negative, status = self._evidence_for(spec)
        if status is Status.BOTH or (hard is not _UNSET and hard != value) or value in negative:
            raise EvidenceConflictError("假设试图覆盖硬证据、明确否定、存在性 False 或 Both")
        if spec.domain.complete and value not in spec.domain.values:
            raise DomainError(f"假设值 {value!r} 不在封闭值域内")
        self._assumptions[address] = value
        self._assumption_tokens[address] = self._runtime_token()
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

    def _new_child_context(self, history_ref) -> "AnalysisContext":
        """fork 的子上下文工厂钩子：子类重写它以保留子类类型与自身规则配置。"""
        return AnalysisContext(history_ref, runtime=self._runtime, world_state=self._world_state,
                               rule_dependencies=self._rule_dependencies.values(),
                               visibility_dependencies=self._visibility_dependencies.values(),
                               origin_id=self._origin_id)

    def fork(self, history_ref) -> "AnalysisContext":
        child = self._new_child_context(history_ref)
        child._specs = dict(self._specs)
        child._assumptions = dict(self._assumptions)
        child._assumption_tokens = dict(self._assumption_tokens)
        child._constraints = list(self._constraints)
        for edge in self.dependency_graph.edges:
            child.dependency_graph.add_edge(edge.source, edge.target, kind=edge.kind,
                                            rule_id=edge.rule_id, version=edge.version)
        child._audit = self._audit.copy()
        child._version = 0
        return child

    def _values_for(self, spec):
        merged = self._merger.merge(spec)
        if merged.value_state == ValueState.BOTH or (merged.value_state == ValueState.DEFERRED and not merged.domain_complete):
            return None
        if merged.value_state == ValueState.UNSATISFIABLE:
            return ()
        return merged.candidates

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
        deferred = set()
        for address, spec in self._specs.items():
            merged = self._merger.merge(spec)
            if merged.hard or merged.value_state == ValueState.BOTH:
                continue
            if merged.value_state == ValueState.DEFERRED and merged.candidates:
                deferred.add(address)
        return deferred

    def _enumerate_rows(self, relevant, budget=None):
        branch_values = {}
        fixed_values = {}
        open_unresolved = []
        zero_candidate = False
        deferred_set = self._deferred_addresses()
        for address in sorted(relevant, key=lambda a: a.key()):
            spec = self._specs[address]
            merged = self._merger.merge(spec)
            if merged.value_state == ValueState.BOTH:
                fixed_values[address] = None
                continue
            if merged.value_state == ValueState.UNSATISFIABLE or (merged.domain_complete and not merged.candidates):
                zero_candidate = True
                break
            if merged.value_state == ValueState.DEFERRED and not merged.domain_complete:
                open_unresolved.append(address)
            elif address in deferred_set:
                branch_values[address] = merged.candidates
            elif merged.candidates:
                fixed_values[address] = merged.candidates[0]
        if zero_candidate:
            return [], (), {}, 0, {}
        if open_unresolved:
            return None, tuple(open_unresolved), {}, 0, {}
        keys = sorted(branch_values, key=lambda a: a.key())
        total = math.prod(len(branch_values[key]) for key in keys) if keys else 1
        iterator = product(*(branch_values[key] for key in keys)) if keys else iter(((),))
        combos = islice(iterator, budget) if budget is not None else iterator
        rows = []
        active = self._active_assumptions()
        assumptions = {address: value for address, value in active.items() if address in relevant}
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
        merged = self._merger.merge(spec)
        if merged.value_state == ValueState.BOTH or merged.evidence_status is Status.BOTH:
            return VariableResolution(address, ValueState.BOTH, (), Status.BOTH, spec.domain.complete, "PR01 Both 证据冲突")
        if merged.hard:
            evidence_status = Status.FALSE if (address.attribute == "existence" and merged.value is False) else Status.TRUE
            return VariableResolution(address, ValueState.RESOLVED, (merged.value,), evidence_status, True,
                                      "有效运行时或基础硬证据")
        if not spec.domain.complete and not merged.candidates and address not in self._active_assumptions():
            return VariableResolution(address, ValueState.DEFERRED, (), merged.evidence_status, False, "开放未知值域未封闭")
        relevant = self._relevant({address})
        rows, unresolved, _, _, _ = self._enumerate_rows(relevant)
        if rows is None:
            return VariableResolution(address, ValueState.UNSUPPORTED, (), merged.evidence_status, False, "开放值域不能有限枚举")
        passing, _ = self._constraint_result(rows)
        values = tuple(sorted({assignment[address] for assignment, _ in passing if address in assignment},
                              key=lambda value: __import__("simulation.runtime.serde", fromlist=["canonical_json"]).canonical_json(value)))
        if not values:
            return VariableResolution(address, ValueState.UNSATISFIABLE, (), merged.evidence_status, True, "约束下无相容候选")
        state = ValueState.RESOLVED if len(values) == 1 else ValueState.DEFERRED
        return VariableResolution(address, state, values, merged.evidence_status, True, "")

    def resolve_joint(self, addresses, *, budget=None) -> JointResolution:
        relevant = self._relevant(set(addresses))
        if any(self._merger.merge(self._specs[address]).value_state == ValueState.BOTH for address in relevant):
            return JointResolution(ValueState.BOTH, (), tuple(sorted(relevant, key=lambda a: a.key())), False, "相关变量含 Both 证据")
        rows, unresolved, _, total, _ = self._enumerate_rows(relevant, budget)
        if rows is None:
            return JointResolution(ValueState.UNSUPPORTED, (), tuple(unresolved), False, "开放值域不能有限枚举")
        passing, _ = self._constraint_result(rows)
        if budget is not None and total > budget:
            return JointResolution(ValueState.BUDGET_EXHAUSTED,
                                   tuple({a: assignment[a] for a in addresses if a in assignment} for assignment, _ in passing),
                                   tuple(unresolved), False, "预算不足")
        combinations = tuple({address: assignment[address] for address in addresses if address in assignment}
                             for assignment, _ in passing)
        if not combinations:
            return JointResolution(ValueState.UNSATISFIABLE, (), tuple(unresolved), True, "联合约束无可行解")
        return JointResolution(ValueState.RESOLVED, combinations, tuple(unresolved), True, "")

    def _engine_and_canonical_rule(self, rule):
        """按规则实现签名分桶缓存：同实现实例共享 canonical 规则与执行器，同身份异实现各自独立。"""
        key = rule_impl_signature(rule)
        if key not in self._engines:
            self._engines[key] = ExecutionEngine(self._runtime, rules=[rule])
            self._canonical_rules[key] = rule
        return self._engines[key], self._canonical_rules[key]

    def _engine(self, rule):
        return self._engine_and_canonical_rule(rule)[0]

    def _event_outcome(self, rule, proposal, assignment, include_observation=False, visibility=None, reads=None,
                       stage="current") -> dict:
        read_list = reads if reads is not None else []
        world = _ContextWorld(self, assignment, read_list, stage=stage)
        engine, canonical_rule = self._engine_and_canonical_rule(rule)
        vr = engine.validate(proposal, world=world)
        legal = True if vr.verdict == "valid" else (False if vr.verdict == "rejected" else None)
        effects = tuple((effect.axis, effect.subject, effect.value) for effect in canonical_rule.effects(proposal, world)) if vr.verdict == "valid" else ()
        observations = {}
        observation_status = {}
        if include_observation and visibility is not None:
            vis_rule = visibility[0]
            needs_location = _visibility_needs_location(vis_rule)
            for observer in visibility[1]:
                candidates = vis_rule.candidate_receivers(proposal)
                if observer not in candidates:
                    obs_status = Status.FALSE
                else:
                    event_status = (Status.BOTH if vr.verdict == "conflict" else
                                    Status.TRUE if legal is True else (Status.FALSE if legal is False else Status.UNKNOWN))
                    if needs_location:
                        loc_eff = world.effective("location", observer)
                        if loc_eff.base_status is Status.BOTH or loc_eff.base_resolution == "conflict":
                            loc_status = Status.BOTH
                        elif loc_eff.value is None:
                            loc_status = Status.UNKNOWN if loc_eff.base_status is not Status.FALSE else Status.FALSE
                        else:
                            loc_status = Status.TRUE if vis_rule.allows_receiver(proposal, loc_eff.value) else Status.FALSE
                        statuses = {event_status, loc_status}
                        obs_status = (Status.BOTH if Status.BOTH in statuses else
                                      Status.FALSE if Status.FALSE in statuses else
                                      Status.UNKNOWN if Status.UNKNOWN in statuses else Status.TRUE)
                    else:
                        obs_status = event_status
                observation_status[observer] = obs_status.value
                observations[observer] = True if obs_status is Status.TRUE else (False if obs_status is Status.FALSE else None)
        return {
            "legal": legal, "verdict": vr.verdict, "overall": vr.overall.value,
            "conditions": [[condition.name, condition.status.value] for condition in vr.conditions],
            "exclusions": [[condition.name, condition.status.value] for condition in vr.conditions
                           if condition.required and condition.status is not Status.TRUE],
            "effects": [list(effect) for effect in effects],
            "observations": observations,
            "observation_status": observation_status,
        }

    def _initial_event_variables(self, dependency, proposal, stage="current") -> set:
        subjects = {proposal.actor, *proposal.objects, proposal.location}
        subjects.update(value for _, value in proposal.participants)
        subjects.discard(None)
        relevant = {address for address in self._specs if address.stage == stage and
                    address.origin_id == self._origin_id and
                    address.attribute in dependency.read_axes and address.entity_id in subjects}
        relevant.update(address for address in self._specs if address.stage == stage and
                        address.origin_id == self._origin_id and
                        address.attribute == "existence" and address.entity_id in subjects)
        relevant.update(dependency.extra_addresses)
        return relevant

    def _base_fields(self, rule, trigger, relevant, complete_worlds, global_state, global_checks) -> dict:
        return dict(history_ref=self.history_ref, context_version=self._version, trigger=trigger,
                    rule_id=rule.rule_id, rule_version=rule.version, records=(), unresolved=0,
                    unresolved_addresses=tuple(sorted(relevant, key=lambda a: a.key())), expanded_addresses=(),
                    original_variables=len(self._specs), expanded_variables=0, complete_worlds=complete_worlds,
                    condition_records=0, evaluation_calls=0, variable_reads=0, unresolved_combinations=0,
                    excluded_count=0, dedup_baseline=None, context_id=self._context_id,
                    runtime_token=self._runtime_token(), dependency_version=self.dependency_graph.version,
                    global_constraint_checks=global_checks, global_consistency=global_state)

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
            if _visibility_needs_location(vis):
                targets = set(observers) | set(vis.candidate_receivers(proposal))
                initial.update(address for address in self._specs if address.stage == stage and
                               address.origin_id == self._origin_id and
                               address.attribute == "location" and address.entity_id in targets)
        relevant = self._relevant(initial)
        global_state, global_checks, complete_worlds, global_witness = self._global_analysis(budget)
        fields = self._base_fields(rule, trigger, relevant, complete_worlds, global_state, global_checks)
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
                               local_coverage_complete=False, reason=invalid_reason, **fields)
        cycles = [cycle for cycle in self.dependency_graph.cycles() if set(cycle) & relevant]
        if cycles:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               local_coverage_complete=False, reason="相关变量存在同刻循环依赖定义", **fields)
        rows, unresolved_open, branch_values, total, _ = self._enumerate_rows(relevant, budget)
        if rows is None:
            return QueryResult(value_state=ValueState.UNSUPPORTED, coverage_complete=False,
                               local_coverage_complete=False, reason="相关开放值域不能按有限候选枚举", **fields)
        passing, excluded = self._constraint_result(rows)
        budget_hit = budget is not None and total > budget
        local_complete = not budget_hit
        reads = []
        records = []
        evaluated_pairs = []
        event_evaluations = 0
        active_assumptions = self._active_assumptions()
        runtime_token = self._runtime_token()
        if global_state == "global-compatible":
            for assignment, fixed in passing:
                event_evaluations += 1
                outcome = self._event_outcome(rule, proposal, assignment, visibility is not None,
                                              visibility if visibility else None, reads, stage)
                record = ConditionRecord(fixed, outcome, rule.version, self.history_ref,
                    context_id=self._context_id, assumptions=tuple(active_assumptions.items()),
                    runtime_token=runtime_token, context_version=self._version,
                    dependency_version=self.dependency_graph.version)
                records.append(record)
                evaluated_pairs.append((assignment, record))
        if budget_hit:
            state, coverage, reason = ValueState.BUDGET_EXHAUSTED, False, "探索预算不足，未枚举组合不作排除"
        elif global_state == "no-global-compatible":
            state, coverage, reason = ValueState.UNSATISFIABLE, False, "其他约束或值域不存在全局相容补全"
        elif global_state == "unverified":
            state, coverage, reason = ValueState.UNSUPPORTED, False, "全局相容性未验证"
        elif not passing:
            state, coverage, reason = ValueState.UNSATISFIABLE, False, "相关约束无可行赋值"
        else:
            all_conflict = bool(records) and all(record.outcome["verdict"] == "conflict" for record in records)
            state = ValueState.BOTH if all_conflict else ValueState.RESOLVED
            coverage = (not all_conflict) and local_complete
            reason = "相关变量含 Both 证据，保留冲突" if all_conflict else ""
            if coverage and not self._records_match_verified(evaluated_pairs):
                state, coverage = ValueState.UNSUPPORTED, False
                reason = "条件记录未通过完整世界匹配验证，拒绝宣称完整覆盖"
        deferred = self._deferred_addresses() - set(branch_values)
        unresolved_addresses = tuple(sorted(deferred, key=lambda a: a.key()))
        expanded_used = set(branch_values)
        self._audit.add(ExpansionRecord(tuple(sorted(expanded_used, key=lambda a: a.key())), trigger,
            "lazy-context", self.history_ref, rule.rule_id, rule.version,
            all(spec.domain.complete for spec in self._specs.values()), reason))
        payload = dict(fields)
        payload.update(dict(
            value_state=state, coverage_complete=coverage, records=tuple(records),
            unresolved=len(deferred), unresolved_addresses=unresolved_addresses,
            expanded_addresses=tuple(sorted(expanded_used, key=lambda a: a.key())),
            original_variables=len(self._specs), expanded_variables=len(expanded_used),
            complete_worlds=complete_worlds, condition_records=len(records),
            evaluation_calls=event_evaluations, variable_reads=len(reads),
            unresolved_combinations=max(0, total - len(rows)) if budget_hit else 0,
            excluded_count=excluded, dedup_baseline=None, reason=reason,
            combination_enumerations=len(rows), event_evaluations=event_evaluations,
            local_coverage_complete=local_complete))
        return QueryResult(**payload)

    def _complete_worlds(self):
        return self._global_analysis(None)[2]

    def _global_analysis(self, budget):
        """返回 (全局相容状态, 约束检查次数, 相容完整世界数, 一个约束见证赋值)；不调用事件求值。"""
        constraint_vars = set().union(*(set(c.variables) for c in self._constraints)) if self._constraints else set()
        factor = 1
        factor_open = False
        for address, spec in self._specs.items():
            if address in constraint_vars:
                continue
            merged = self._merger.merge(spec)
            if merged.value_state == ValueState.BOTH:
                continue
            if merged.value_state == ValueState.DEFERRED and not merged.domain_complete:
                factor_open = True
                continue
            count = len(merged.candidates)
            if count == 0:
                return "no-global-compatible", 0, 0, None
            factor *= count
        if not constraint_vars:
            return "global-compatible", 0, (None if factor_open else factor), {}
        if not constraint_vars <= set(self._specs):
            return "unverified", 0, None, None
        values_map = {}
        for address in sorted(constraint_vars, key=lambda a: a.key()):
            merged = self._merger.merge(self._specs[address])
            if merged.value_state == ValueState.BOTH or (merged.value_state == ValueState.DEFERRED and not merged.domain_complete):
                return "unverified", 0, None, None
            values = merged.candidates
            if not values:
                return "no-global-compatible", 0, 0, None
            values_map[address] = values
        keys = sorted(values_map, key=lambda a: a.key())
        total = math.prod(len(values_map[key]) for key in keys) if keys else 1
        if budget is not None and budget < total:
            return "unverified", 0, None, None
        combos = product(*(values_map[key] for key in keys)) if keys else iter(((),))
        checks = 0
        count = 0
        first_witness = None
        for combo in combos:
            checks += 1
            assignment = dict(zip(keys, combo))
            if self.constraints_satisfied(assignment):
                count += 1
                if first_witness is None:
                    first_witness = assignment
        if count == 0:
            return "no-global-compatible", checks, 0, None
        complete_worlds = None if factor_open else count * factor
        return "global-compatible", checks, complete_worlds, first_witness

    def _records_match_verified(self, evaluated_pairs) -> bool:
        if not evaluated_pairs:
            return False
        constraint_vars = sorted(set().union(*(set(c.variables) for c in self._constraints))
                                 if self._constraints else set(), key=lambda a: a.key())
        for assignment, record in evaluated_pairs:
            for key, expected in record.fixed.items():
                if key in assignment and assignment[key] != expected:
                    return False
            for key, expected in record.assumptions:
                if key in assignment and assignment[key] != expected:
                    return False
            seed = dict(assignment)
            full = self._constraint_extension(seed, constraint_vars)
            if full is None:
                return False
            for address, spec in self._specs.items():
                if address in full:
                    continue
                merged = self._merger.merge(spec)
                if merged.candidates:
                    full[address] = merged.candidates[0]
                elif merged.value_state == ValueState.BOTH and spec.domain.complete and spec.domain.values:
                    full[address] = spec.domain.values[0]
                elif spec.domain.complete is False:
                    placeholder = "__open-world-value__"
                    while placeholder in merged.negative_values:
                        placeholder += "_"
                    full[address] = placeholder
                else:
                    return False
            if not self.constraints_satisfied(full) or not self.matches(record, full):
                return False
        return True

    def _constraint_extension(self, seed, constraint_vars):
        missing = [address for address in constraint_vars if address not in seed and address in self._specs]
        current = dict(seed)

        def backtrack(index):
            if index == len(missing):
                return dict(current) if self.constraints_satisfied(current) else None
            address = missing[index]
            merged = self._merger.merge(self._specs[address])
            for value in merged.candidates:
                current[address] = value
                if self._constraints_partial_ok(current):
                    found = backtrack(index + 1)
                    if found is not None:
                        return found
            current.pop(address, None)
            return None

        return backtrack(0)

    def matches(self, record: ConditionRecord, world_assignment) -> bool:
        if (record.context_id != self._context_id or record.history_ref != self.history_ref or
                record.runtime_token != self._runtime_token() or
                record.context_version != self._version or
                record.dependency_version != self.dependency_graph.version):
            return False
        normalized = {}
        for key, value in world_assignment.items():
            if isinstance(key, AttributeAddress):
                normalized[key] = value
            elif isinstance(key, tuple) and len(key) == 2:
                candidates = [address for address in self._specs
                              if address.attribute == key[0] and address.entity_id == key[1] and
                              address.origin_id == self._origin_id]
                current = [address for address in candidates if address.stage == "current"]
                chosen = current[0] if len(current) == 1 else (candidates[0] if len(candidates) == 1 else None)
                if chosen is not None:
                    normalized[chosen] = value
        for address, expected in record.fixed.items():
            if address not in normalized or normalized[address] != expected:
                return False
        for address, expected in record.assumptions:
            if address not in normalized or normalized[address] != expected:
                return False
        for address, spec in self._specs.items():
            merged = self._merger.merge(spec)
            if merged.value_state == ValueState.BOTH or merged.evidence_status is Status.BOTH:
                if address not in normalized:
                    return False
                b_value = normalized[address]
                if b_value in spec.negative_values or (spec.domain.complete and b_value not in spec.domain.values):
                    return False
                continue
            if address not in normalized:
                return False
            value = normalized[address]
            if value in merged.negative_values:
                return False
            if merged.hard:
                if value != merged.value:
                    return False
            elif spec.domain.complete and (not merged.candidates or value not in merged.candidates):
                return False
        if not self.constraints_satisfied(normalized):
            return False
        return True

    def full_expansion_baseline(self, rule, proposal, *, visibility=None) -> BaselineReport:
        rows, unresolved, _, total, _ = self._enumerate_rows(set(self._specs))
        if rows is None:
            return BaselineReport(0, 0, 0, 0)
        passing, _ = self._constraint_result(rows)
        outcomes = set()
        calls = 0
        for assignment, _ in passing:
            calls += 1
            outcome = self._event_outcome(rule, proposal, assignment, visibility is not None,
                                          visibility, [])
            outcomes.add(__import__("simulation.runtime.serde", fromlist=["canonical_json"]).canonical_json(outcome))
        complete_worlds = self._complete_worlds()
        return BaselineReport(complete_worlds or 0, len(passing), len(outcomes), calls)
