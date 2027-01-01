#!/usr/bin/env python3
"""PR06 因果依赖与延迟实例化独立测试（不引 pytest）。"""
from __future__ import annotations

import itertools
import operator
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import Status  # noqa: E402
from simulation.dependency import (  # noqa: E402
    AddressError, AllowedCombinations, AttributeAddress, CandidateRestriction,
    AnalysisContext, ConstraintError, DependencyGraph, Domain, DomainError, Equals,
    EvidenceConflictError, MutuallyExclusive, NotEquals, RuleDependency, ValueState,
    VariableId, domain_for_address, variable_id,
)
from simulation import Evidence, EvidenceKind, Ordering, Entity, Attribute, Candidate, load_world_state  # noqa: E402
from simulation.world import WorldState  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution import EventProposal, EffectiveValue, ExecutionEngine  # noqa: E402
from simulation.execution.rules import EventRule  # noqa: E402
from simulation.execution.conditions import ConditionResult  # noqa: E402
from simulation.history import HistoryManager  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.cognition import VisibilityRule  # noqa: E402


def check_d01():
    a = AttributeAddress("lamp", "custodian", stage="t5", origin_id="origin")
    b = AttributeAddress("lamp", "custodian", stage="t5", origin_id="origin")
    assert a == b and variable_id(a) == variable_id(b), "字段 address 同源同阶段地址不稳定"
    assert a != AttributeAddress("lamp", "custodian", stage="t6", origin_id="origin"), \
        "字段 address 不同阶段被合并"
    assert a != AttributeAddress("lamp", "holder", stage="t5", origin_id="origin"), \
        "字段 address 不同属性被合并"
    assert a != AttributeAddress("lamp", "custodian", stage="t5", origin_id="other"), \
        "字段 address 不同来源被合并"


def check_d02():
    for bad in (("", "axis"), ("e", "")):
        try:
            AttributeAddress(bad[0], bad[1])
        except AddressError:
            pass
        else:
            raise AssertionError("字段 address 非法空身份未拒绝")
    assert str(variable_id(AttributeAddress("lamp", "custodian"))) != str(variable_id(AttributeAddress("lamp", "holder"))), \
        "字段 variable_id 与属性身份混用"


def check_d03():
    assert Domain.boolean().values == (True, False) and Domain.boolean().complete
    assert Domain.enumeration(("a", "b")).values == ("a", "b")
    assert Domain.entity_refs(("e1", "e2")).values == ("e1", "e2")
    assert Domain.single("x").values == ("x",)
    open_domain = Domain.open_unknown()
    assert open_domain.values is None and open_domain.complete is False and open_domain.kind == "open"
    empty = Domain.empty()
    assert empty.values == () and empty.complete and empty.kind == "empty"


def check_d04():
    for call in ((lambda: Domain.enumeration(())), (lambda: Domain.enumeration(("a", "a"))),
                 (lambda: Domain.enumeration(("a", [],)))):
        try:
            call()
        except DomainError:
            pass
        else:
            raise AssertionError("字段 domain 非法枚举未拒绝")
    open_domain = Domain.open_unknown()
    assert not open_domain.is_complete_enumeration(), "字段 open_domain 被当成完整枚举"


def check_d05():
    values = {AttributeAddress("e", "x"): 1}
    assert Equals(AttributeAddress("e", "x"), value=1).evaluate(values) is True
    assert NotEquals(AttributeAddress("e", "x"), value=2).evaluate(values) is True
    assert CandidateRestriction(AttributeAddress("e", "x"), (1, 2)).evaluate(values) is True


def check_d06():
    q, b = AttributeAddress("q", "shortage"), AttributeAddress("b", "shortage")
    rule = AllowedCombinations(({q: True, b: False}, {q: False, b: True}))
    assert rule.evaluate({q: True, b: False}) is True
    assert rule.evaluate({q: True, b: True}) is False
    assert rule.variables == (q, b) or set(rule.variables) == {q, b}


def check_d07():
    a, b = AttributeAddress("a", "x"), AttributeAddress("b", "x")
    assert MutuallyExclusive((a, b)).evaluate({a: True, b: False}) is True
    assert MutuallyExclusive((a, b)).evaluate({a: True, b: True}) is False


def check_d08():
    a, b, c = (AttributeAddress("e", "x", stage=str(i)) for i in range(3))
    graph = DependencyGraph()
    graph.add_edge(a, b, kind="constraint", rule_id="r", version=1)
    graph.add_edge(b, c, kind="read", rule_id="r", version=1)
    assert graph.indirect_dependencies(a).addresses == (b, c), "字段 indirect 间接依赖闭包遗漏"
    assert not graph.has_cycle()


def check_d09():
    a = AttributeAddress("e", "x", stage="t1")
    b = AttributeAddress("e", "x", stage="t2")
    c = AttributeAddress("e", "y", stage="t1")
    d = AttributeAddress("e", "y", stage="t2")
    graph = DependencyGraph()
    graph.add_edge(a, b, kind="constraint")
    graph.add_edge(b, c, kind="constraint")
    graph.add_edge(c, a, kind="constraint")
    graph.add_edge(c, d, kind="feedback")
    assert graph.has_cycle() is True, "字段 cycle 循环未检测"
    cycles = graph.cycles()
    assert any(len(cycle) >= 3 for cycle in cycles), "字段 cycle 未返回具体环"


def check_d10():
    graph = DependencyGraph()
    t1 = AttributeAddress("e", "x", stage="t1")
    t2 = AttributeAddress("e", "x", stage="t2")
    graph.add_edge(t1, t2, kind="feedback")
    graph.add_edge(t2, t1, kind="feedback")
    assert graph.cycles() == (), "字段 cycle 跨时间反馈被误判同刻无解循环"


def micro_world():
    def ev(eid, field):
        return Evidence(kind=EvidenceKind.EVENT, card_id=eid, rel=f"{eid}.md", digest="d",
                        card_status="canon", source_field=field, event_kind="move",
                        when=1, when_sort=1, ordering=Ordering.WHEN_SORT)

    def attr(axis, subject, value):
        return Attribute(axis, subject, (Candidate(value, support=(ev(f"ev-{subject}", axis),)),))

    entities = {eid: Entity(eid, "character", eid, "card") for eid in ("li", "zhang", "wang", "zhao")}
    entities.update({eid: Entity(eid, "item", eid, "card") for eid in ("lamp", "other")})
    entities.update({eid: Entity(eid, "location", eid, "card") for eid in ("dock", "warehouse")})
    attributes = {
        ("location", "li"): attr("location", "li", "dock"),
        ("location", "lamp"): attr("location", "lamp", "dock"),
    }
    return WorldState(root=Path("<pr06>"), entities=entities, timeline=(), attributes=attributes,
                      existences={}, anomalies=(), unreadable=(), issues=())


def micro_runtime():
    rt = create_runtime(micro_world())
    rt.advance_clock(5)
    return rt


CUST = AttributeAddress("lamp", "custodian")
WL = AttributeAddress("wang", "location")
ZL = AttributeAddress("zhao", "location")
UL = AttributeAddress("other", "location")


def custody_dep(*, complete=True):
    return RuleDependency.from_event_rule(CustodyTransferRule(), complete=complete)


def proposal(event_id="ev-handoff"):
    return EventProposal(event_id=event_id, event_type="custody_transfer", actor="li",
        participants=(("receiver", "wang"),), objects=("lamp",), at=5,
        location="dock", origin="test")


def visibility_rule():
    return VisibilityRule(rule_id="watch", event_type="custody_transfer",
        observation_type="witness", receiver_mode="at_location", watchers=("zhao",),
        require_same_location=True, visible_fields=("custodian",), label="现场观察")


class ReferenceWorld:
    """独立穷举参照的 world 接口：不调用 AnalysisContext 或其内部求值函数。"""
    def __init__(self, base, assignment):
        self._base = base
        self.assignment = assignment
        self._rt = micro_runtime()
        self._base_world = self._rt.state()
        self._values = {}
        for (axis, subject), attribute in self._base_world.attributes.items():
            self._values[(axis, subject)] = attribute.value
        for address, value in assignment.items():
            self._values[(address.attribute, address.entity_id)] = value
        self.reads = []

    def state(self):
        return self._base_world

    def clock(self):
        return self._rt.clock()

    def effective(self, axis, subject):
        self.reads.append((axis, subject))
        value = self._values.get((axis, subject))
        return EffectiveValue(axis, subject, value, "reference", None, (), Status.TRUE if value is not None else Status.UNKNOWN,
                              "determined" if value is not None else "no-evidence", (), value is None)

    def existence_of(self, entity_id):
        return Status.TRUE, (), "card"


def reference_eval(rule, prop, full_assignment, visibility=None):
    world = ReferenceWorld(None, full_assignment)
    engine = ExecutionEngine(world._rt, rules=[rule])
    vr = engine.validate(prop, world=world)
    legal = True if vr.verdict == "valid" else (False if vr.verdict == "rejected" else None)
    effects = [list(item) for item in ((e.axis, e.subject, e.value) for e in rule.effects(prop, world))] if legal is True else []
    observations = {}
    observation_status = {}
    if visibility is not None:
        vis = visibility_rule()
        allowed = vis.candidate_receivers(prop)
        for observer in visibility:
            if observer not in allowed:
                obs_status = Status.FALSE
            else:
                loc_eff = world.effective("location", observer)
                if loc_eff.base_status is Status.BOTH:
                    loc_status = Status.BOTH
                elif loc_eff.value is None:
                    loc_status = Status.UNKNOWN
                else:
                    loc_status = Status.TRUE if vis.allows_receiver(prop, loc_eff.value) else Status.FALSE
                event_status = Status.BOTH if vr.verdict == "conflict" else (
                    Status.TRUE if legal is True else (Status.FALSE if legal is False else Status.UNKNOWN))
                statuses = {event_status, loc_status}
                obs_status = (Status.BOTH if Status.BOTH in statuses else
                              Status.FALSE if Status.FALSE in statuses else
                              Status.UNKNOWN if Status.UNKNOWN in statuses else Status.TRUE)
            observation_status[observer] = obs_status.value
            observations[observer] = True if obs_status is Status.TRUE else (False if obs_status is Status.FALSE else None)
    return {
        "legal": legal, "verdict": vr.verdict, "overall": vr.overall.value,
        "conditions": [[c.name, c.status.value] for c in vr.conditions],
        "exclusions": [[c.name, c.status.value] for c in vr.conditions if c.required and c.status is not Status.TRUE],
        "effects": effects, "observations": observations, "observation_status": observation_status,
    }


def all_four_combos():
    return [{CUST: c, WL: w, ZL: z, UL: u}
            for c in ("li", "zhang") for w in ("dock", "warehouse")
            for z in ("dock", "warehouse") for u in ("dock", "warehouse")]


def base_experiment_context():
    rt = micro_runtime()
    ctx = AnalysisContext("root", runtime=rt, rule_dependencies=[custody_dep()])
    ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    ctx.add_variable(WL, Domain.enumeration(("dock", "warehouse")))
    ctx.add_variable(ZL, Domain.enumeration(("dock", "warehouse")))
    ctx.add_variable(UL, Domain.enumeration(("dock", "warehouse")))
    return ctx


def check_d11():
    ctx = base_experiment_context()
    result = ctx.resolve(CUST)
    assert result.value_state == ValueState.DEFERRED and set(result.candidates) == {"li", "zhang"}, \
        "字段 value_state 未决变量被静默固定"
    fixed = ctx.add_variable(AttributeAddress("lamp", "location"), Domain.enumeration(("dock", "warehouse")), base_value="dock")
    assert fixed is not None and ctx.resolve(AttributeAddress("lamp", "location")).value == "dock", \
        "字段 hard_value 已确定基础值未保持"


def check_d12():
    from simulation.evidence import Attribute, Candidate
    negative = Evidence(kind=EvidenceKind.ASSERTION, card_id="n", rel="n.md", digest="d",
                        card_status="canon", source_field="custody_of")
    rt = micro_runtime()
    ctx = AnalysisContext("root", runtime=rt)
    ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")), negative_values=("zhang",))
    result = ctx.resolve(CUST)
    assert result.candidates == ("li",), "字段 negative_values PR01 明确否定被候选覆盖"
    ctx2 = AnalysisContext("both", runtime=micro_runtime())
    ctx2.add_variable(AttributeAddress("b", "x"), Domain.enumeration(("a", "b")), evidence_status=Status.BOTH)
    both = ctx2.resolve(AttributeAddress("b", "x"))
    assert both.value_state == ValueState.BOTH and both.evidence_status is Status.BOTH and both.value is None, \
        "字段 evidence_status Both 被任意裁决"


def check_d13():
    ctx = AnalysisContext("open", runtime=micro_runtime())
    ctx.add_variable(CUST, Domain.open_unknown())
    resolved = ctx.resolve(CUST)
    assert resolved.value_state == ValueState.DEFERRED and resolved.domain_complete is False and not resolved.candidates, \
        "字段 open_domain 开放未知被封闭"
    query = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert query.value_state == ValueState.UNSUPPORTED and query.coverage_complete is False, \
        "字段 unsupported 开放域无法枚举时未如实标注"


def check_d14():
    q, b = AttributeAddress("q", "shortage"), AttributeAddress("b", "shortage")
    ctx = AnalysisContext("constraints", runtime=micro_runtime())
    ctx.add_variable(q, Domain.boolean())
    ctx.add_variable(b, Domain.boolean())
    ctx.add_constraint(AllowedCombinations(({q: True, b: False}, {q: False, b: True})))
    resolved = ctx.resolve(q)
    assert resolved.value_state == ValueState.DEFERRED and set(resolved.candidates) == {True, False}
    ctx.assume(q, True)
    assert ctx.resolve(b).value is False, "字段 joint_constraint 合法组合约束未生效"
    tight = AnalysisContext("tight", runtime=micro_runtime())
    tight.add_variable(q, Domain.boolean())
    tight.add_variable(b, Domain.boolean())
    tight.add_constraint(AllowedCombinations(({q: True, b: False}, {q: False, b: True})))
    budget = tight.resolve_joint((q, b), budget=1)
    assert budget.value_state == ValueState.BUDGET_EXHAUSTED and budget.coverage_complete is False, \
        "字段 budget 预算不足被当作逻辑不可满足"
    impossible = AnalysisContext("impossible", runtime=micro_runtime())
    impossible.add_variable(q, Domain.boolean())
    impossible.add_constraint(AllowedCombinations(({q: True},)))
    impossible.assume(q, False)
    assert impossible.resolve(q).value_state == ValueState.UNSATISFIABLE, \
        "字段 unsatisfiable 矛盾假设未被识别"


def check_d15():
    ctx = base_experiment_context()
    left = ctx.fork("history-A")
    right = ctx.fork("history-B")
    left.assume(CUST, "li")
    right.assume(CUST, "zhang")
    assert ctx.resolve(CUST).value_state == ValueState.DEFERRED, "字段 branch_isolation 子假设污染父上下文"
    assert left.resolve(CUST).value == "li" and right.resolve(CUST).value == "zhang", \
        "字段 branch_isolation 兄弟假设相互污染"
    hard_address = AttributeAddress("lamp", "location")
    ctx.add_variable(hard_address, Domain.enumeration(("dock", "warehouse")), base_value="dock")
    try:
        ctx.assume(hard_address, "warehouse")
    except EvidenceConflictError:
        pass
    else:
        raise AssertionError("字段 hard_evidence 假设覆盖基础硬证据")


def check_d16():
    ctx = base_experiment_context()
    incomplete = custody_dep(complete=False)
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=incomplete)
    assert result.value_state == ValueState.UNSUPPORTED and result.coverage_complete is False and result.expanded_variables == 0, \
        "字段 conservative_rule 不完整规则依赖仍宣称变量可忽略"


def check_d17():
    ctx = base_experiment_context()
    helper = AttributeAddress("helper", "enabled")
    ctx.add_variable(helper, Domain.boolean())
    ctx.add_constraint(Equals(helper, value=True))
    from simulation.dependency import DependencyGraph
    graph = ctx.dependency_graph
    graph.add_edge(helper, CUST, kind="constraint", rule_id="link", version=1)
    graph.add_edge(CUST, WL, kind="read", rule_id="link", version=1)
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert helper in result.expanded_addresses, "字段 indirect_dependency 约束闭包变量未纳入联合展开"
    assert result.expanded_variables >= 3, "字段 expanded_variables 间接变量计数遗漏"


def check_d18():
    ctx = base_experiment_context()
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert ctx.is_current(result) is True, "字段 version 新结果误判过期"
    ctx.add_constraint(CandidateRestriction(ZL, ("dock",)))
    assert ctx.is_current(result) is False, "字段 version 规则/约束变化后旧结果仍可用"


def check_d19():
    rt = micro_runtime()
    ctx = AnalysisContext("pure", runtime=rt)
    ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    before_clock = rt.clock().now
    before_changes = rt.changes()
    before_records = rt.execution_records()
    before_overrides = rt.overrides()
    ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert rt.clock().now == before_clock and rt.changes() == before_changes and \
        rt.execution_records() == before_records and rt.overrides() == before_overrides, \
        "字段 read_only 查询推进时钟、提交差分或创建正式事件"
    assert rt.override("custodian", "lamp") is None, "字段 assumption 假设写进了正式世界覆盖层"


def check_experiment_a():
    ctx = base_experiment_context()
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep(), trigger="experiment-A")
    assert result.value_state == ValueState.RESOLVED and result.coverage_complete is True, "字段 experiment_A.status 查询未完整解析"
    assert result.original_variables == 4 and result.expanded_variables == 2, \
        f"字段 experiment_A.expanded 展开变量错误：{result.expanded_variables}"
    assert result.complete_worlds == 16 and result.condition_records == 4, \
        f"字段 experiment_A.records 组合数错误：{result.complete_worlds}/{result.condition_records}"
    assert result.unresolved == 2 and result.evaluation_calls == 4 and result.variable_reads > 0, \
        "字段 experiment_A.metrics 未解析、求值或读取计数错误"
    assert ZL not in result.expanded_addresses and UL not in result.expanded_addresses, \
        "字段 experiment_A.irrelevant 无关变量被提前展开"
    for full in all_four_combos():
        expected = reference_eval(CustodyTransferRule(), proposal(), full)
        matches = [record for record in result.records
                   if all(full.get(key) == value for key, value in record.fixed.items())]
        assert len(matches) == 1, "字段 experiment_A.coverage 条件记录未唯一覆盖完整世界"
        actual = matches[0].to_dict()["outcome"]
        assert actual == expected, f"字段 experiment_A.outcome 条件记录与完整世界不同：{actual} != {expected}"
    assert result.dedup_baseline is None, "字段 default_baseline 默认查询仍隐式运行全量去重基线"
    baseline = ctx.full_expansion_baseline(CustodyTransferRule(), proposal())
    assert baseline.complete_worlds == 16 and baseline.compatible_worlds == 16 and baseline.evaluation_calls == 16 and \
        0 < baseline.dedup_count <= 16, "字段 explicit_baseline 独立基线入口结果错误"
    assert result.metrics["expanded_variables"] == 2 and result.metrics["condition_records"] == 4 and \
        result.metrics["excluded"] == result.excluded_count, "字段 metrics 确定性计数字典不一致"


def check_experiment_b():
    ctx = base_experiment_context()
    legal = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert legal.expanded_variables == 2 and legal.unresolved == 2
    assert ZL not in legal.expanded_addresses and UL not in legal.expanded_addresses
    observed = ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",))
    assert observed.expanded_variables == 3 and UL not in observed.expanded_addresses, \
        f"字段 experiment_B.observation_relevance 观察依赖展开错误：{observed.expanded_variables}"
    for full in all_four_combos():
        expected = reference_eval(CustodyTransferRule(), proposal(), full, visibility=("zhao",))
        matches = [r for r in observed.records if all(full.get(k) == v for k, v in r.fixed.items())]
        assert len(matches) == 1 and matches[0].to_dict()["outcome"] == expected, \
            f"字段 experiment_B.outcome 观察结果与完整世界不一致：{matches[0].to_dict()['outcome'] if matches else None} != {expected}"


def check_experiment_c():
    q = AttributeAddress("qinghe", "shortage")
    b = AttributeAddress("baishi", "shortage")
    ctx = AnalysisContext("food", runtime=micro_runtime())
    ctx.add_variable(q, Domain.boolean())
    ctx.add_variable(b, Domain.boolean())
    ctx.add_constraint(AllowedCombinations(({q: True, b: False}, {q: False, b: True})))
    direct = ctx.resolve(q)
    assert set(direct.candidates) == {True, False} and direct.value_state == ValueState.DEFERRED
    pair = ctx.resolve_joint((q, b))
    assert pair.value_state == ValueState.RESOLVED and len(pair.combinations) == 2, \
        "字段 experiment_C.legal_combinations 恰好一缺粮的合法组合错误"
    for assignment in ({q: True, b: True}, {q: False, b: False}):
        assert not ctx.constraints_satisfied(assignment), "字段 experiment_C.illegal 非法组合被接受"
    ctx.assume(q, True)
    assert ctx.resolve(b).value is False, "字段 experiment_C.evidence_shrink 证据收缩错误"
    conflict = AnalysisContext("conflict", runtime=micro_runtime())
    conflict.add_variable(q, Domain.boolean())
    conflict.add_constraint(AllowedCombinations(({q: False},)))
    conflict.assume(q, True)
    assert conflict.resolve(q).value_state == ValueState.UNSATISFIABLE, "字段 experiment_C.conflict 冲突被掩盖"
    fresh = AnalysisContext("budget", runtime=micro_runtime())
    fresh.add_variable(q, Domain.boolean())
    fresh.add_variable(b, Domain.boolean())
    fresh.add_constraint(AllowedCombinations(({q: True, b: False}, {q: False, b: True})))
    limited = fresh.resolve_joint((q, b), budget=1)
    assert limited.value_state == ValueState.BUDGET_EXHAUSTED, "字段 experiment_C.budget 预算不足未区分"


def check_experiment_d():
    parent = AnalysisContext("history-root", runtime=micro_runtime())
    parent.add_variable(CUST, Domain.enumeration(("li", "wang")) if "wang" in ("li", "wang") else Domain.enumeration(("li", "wang")))
    a = parent.fork("branch-A")
    b = parent.fork("branch-B")
    a.assume(CUST, "li")
    b.assume(CUST, "wang")
    assert parent.resolve(CUST).value_state == ValueState.DEFERRED, "字段 experiment_D.parent 父历史被假设污染"
    assert a.resolve(CUST).value == "li" and b.resolve(CUST).value == "wang"
    assert a.history_ref != b.history_ref and a.history_ref != parent.history_ref


def check_experiment_e():
    ctx = base_experiment_context()
    allowed_rule = AllowedCombinations((
        {CUST: "li", WL: "dock"}, {CUST: "zhang", WL: "warehouse"},
    ))
    ctx.add_constraint(allowed_rule)
    rule = CustodyTransferRule()
    lazy = ctx.evaluate_event(rule, proposal(), dependency=custody_dep())
    observed = ctx.evaluate_observation(visibility_rule(), rule, proposal(), ("zhao",))
    full_worlds = all_four_combos()
    for result, visibility in ((lazy, None), (observed, ("zhao",))):
        assert result.coverage_complete and result.unresolved_combinations == 0, "字段 experiment_E.coverage 未完整覆盖声明范围"
        for full in full_worlds:
            expected = reference_eval(rule, proposal(), full, visibility=visibility)
            matches = [r for r in result.records if all(full.get(k) == v for k, v in r.fixed.items())]
            if allowed_rule.evaluate(full):
                assert len(matches) == 1, "字段 experiment_E.coverage 合法世界未恰好覆盖一次"
                actual = matches[0].to_dict()["outcome"]
                assert actual == expected, f"字段 experiment_E.equivalence 目标字段不一致：{actual} != {expected}"
            else:
                assert len(matches) == 0, "字段 experiment_E.coverage 非法世界被条件记录覆盖"


def check_d20():
    ctx = AnalysisContext("unknown", runtime=micro_runtime())
    ctx.add_variable(CUST, Domain.single("li"), base_value="li")
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert result.condition_records == 1 and result.records[0].outcome["legal"] is None and \
        result.records[0].outcome["verdict"] == "unresolved", \
        "字段 unknown 未决证据被当作 False 拒绝"


def check_d21():
    w = micro_world()
    w.entities["other"] = Entity("other", "item", "other", "unconfirmed")
    rt = create_runtime(w)
    rt.advance_clock(5)
    assert __import__("simulation.execution.effective", fromlist=["EffectiveWorld"]).EffectiveWorld(rt).existence_of("other")[0] is Status.UNKNOWN, \
        "字段 fixture D21 实体 other 存在性应为 Unknown 才允许候选展开"
    ctx = AnalysisContext("existence", runtime=rt, rule_dependencies=[custody_dep()])
    other_cust = AttributeAddress("other", "custodian")
    item_loc = AttributeAddress("other", "location")
    exist = AttributeAddress("other", "existence")
    ctx.add_variable(other_cust, Domain.enumeration(("li", "zhang")))
    ctx.add_variable(item_loc, Domain.enumeration(("dock", "warehouse")))
    ctx.add_variable(exist, Domain.boolean())
    prop = EventProposal(event_id="ev-other", event_type="custody_transfer", actor="li",
        participants=(("receiver", "wang"),), objects=("other",), at=5,
        location="dock", origin="test")
    result = ctx.evaluate_event(CustodyTransferRule(), prop, dependency=custody_dep())
    assert item_loc in result.expanded_addresses and exist in result.expanded_addresses, \
        "字段 existence_dependency 物品位置或存在性依赖遗漏"
    for r in result.records:
        item_status = dict(r.outcome["conditions"])["item_exists"]
        expected = "True" if r.fixed[exist] is True else "False"
        assert item_status == expected, f"字段 existence_candidate 候选存在值未决定 item_exists：{item_status} != {expected}"


def check_d22():
    a, b = CUST, WL
    ctx = AnalysisContext("cycle", runtime=micro_runtime(), rule_dependencies=[custody_dep()])
    ctx.add_variable(a, Domain.boolean())
    ctx.add_variable(b, Domain.boolean())
    ctx.dependency_graph.add_edge(a, b, kind="constraint", rule_id="c", version=1)
    ctx.dependency_graph.add_edge(b, a, kind="constraint", rule_id="c", version=1)
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert result.value_state == ValueState.UNSUPPORTED and result.coverage_complete is False, \
        "字段 cycle 同刻循环依赖未保守返回未验证"


def check_d23():
    from simulation.dependency import RuleDependency
    ctx = base_experiment_context()
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    class V2(CustodyTransferRule):
        version = 2
    ctx.update_rule_dependency(RuleDependency.from_event_rule(V2(), complete=True))
    assert ctx.is_current(result) is False, "字段 rule_version 规则版本变化后旧结果未失效"
    ctx.rebind("other-history")
    assert ctx.is_current(result) is False and ctx.history_ref == "other-history", \
        "字段 history_state 所属历史变化后旧结果未失效"


def check_d24():
    ctx = base_experiment_context()
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep(), trigger="audit-check")
    records = ctx.audit_records()
    assert len(records) == 1 and records[0].trigger == "audit-check" and \
        records[0].history_ref == ctx.history_ref and records[0].rule_version == 1 and \
        CUST in records[0].addresses and WL in records[0].addresses, \
        "字段 audit 展开依据、规则版本或历史来源缺失"


def check_d25():
    ctx = base_experiment_context()
    hard_address = AttributeAddress("lamp", "location")
    ctx.add_variable(hard_address, Domain.enumeration(("dock", "warehouse")), base_value="dock")
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert result.complete_worlds == 16, f"字段 complete_worlds 硬值变量不应按完整域翻倍：{result.complete_worlds}"


def check_experiment_f():
    ctx = base_experiment_context()
    calls = []
    original = ctx._event_outcome
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    ctx._event_outcome = counted
    zero = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep(), budget=0)
    assert zero.value_state == ValueState.BUDGET_EXHAUSTED and len(calls) == 0 and \
        zero.combination_enumerations == 0 and zero.event_evaluations == 0 and zero.evaluation_calls == 0 and \
        zero.variable_reads == 0, f"字段 budget_zero 预算 0 仍执行求值：calls={len(calls)}"
    one = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep(), budget=1)
    assert one.combination_enumerations == 1 and len(calls) == one.event_evaluations <= 1 and \
        one.dedup_baseline is None, "字段 real_budget 预算 1 的枚举或事件求值计数不符"
    wide = base_experiment_context()
    for index in range(30):
        wide.add_variable(AttributeAddress(f"irrelevant-{index}", "custom"), Domain.boolean())
    before = len(wide.audit_records())
    lazy = wide.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert lazy.expanded_variables == 2 and lazy.dedup_baseline is None and len(wide.audit_records()) == before + 1, \
        "字段 lazy_only 无关变量多时分流基线或提前展开"


def check_experiment_g():
    results = []
    for values in (("li", "zhang"), ("zhang", "li")):
        ctx = AnalysisContext("both", runtime=micro_runtime())
        ctx.add_variable(CUST, Domain.enumeration(values), evidence_status=Status.BOTH)
        single = ctx.resolve(CUST)
        joint = ctx.resolve_joint((CUST,))
        event = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
        results.append((single, joint, [dict(r.outcome) for r in event.records]))
        assert single.value_state == ValueState.BOTH and single.value is None and joint.value_state == ValueState.BOTH, \
            "字段 both_consistent Both 在单属性或联合查询被裁决"
        assert event.records and all(r.outcome["verdict"] == "conflict" for r in event.records), \
            "字段 both_consistent Both 在事件验证被裁决"
        observed = ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                            event_dependency=custody_dep())
        assert observed.value_state == ValueState.BOTH and all(
            value is None for r in observed.records for value in r.outcome["observations"].values()), \
            "字段 both_observation Both 冲突在观察分析被裁决成 False"
    assert results[0][0].candidates == results[1][0].candidates and results[0][2] == results[1][2], \
        "字段 permutation_invariance 调换候选顺序改变了事件结论"
    hard = AnalysisContext("hard", runtime=micro_runtime())
    try:
        hard.add_variable(AttributeAddress("lamp", "location"), Domain.enumeration(("dock", "warehouse")),
                          base_value="warehouse")
    except EvidenceConflictError:
        pass
    else:
        raise AssertionError("字段 hard_guard 显式 base_value 覆盖了 PR01 硬证据")


def check_experiment_h():
    world = micro_world()
    lamp_loc = world.attributes[("location", "lamp")]
    lamp = Attribute("custodian", "lamp", (Candidate("li", support=lamp_loc.candidates[0].support),))
    world.attributes[("custodian", "lamp")] = lamp
    world.attributes[("location", "wang")] = Attribute("location", "wang", lamp_loc.candidates)
    rt = create_runtime(world)
    rt.advance_clock(5)
    manager = HistoryManager(mode="research")
    branch = manager.create_root(rt, history_id="h", execution_rules=[CustodyTransferRule()])
    ctx = AnalysisContext(str(branch.history_id), runtime=branch.runtime, rule_dependencies=[custody_dep()])
    ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    before = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert before.records[0].outcome["verdict"] == "valid" and ctx.resolve(CUST).value == "li"
    committed = branch.execute_event(proposal())
    assert committed.status == "Committed", "字段 fixture 正式交接未提交"
    assert not ctx.is_current(before), "字段 runtime_version 世界推进后旧结果仍有效"
    assert ctx.resolve(CUST).value == "wang", "字段 current_runtime_value 重查仍读旧基础值"
    after = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert after.records and all(r.outcome["verdict"] == "rejected" for r in after.records), \
        "字段 current_runtime_value 已交接后仍允许重复交接"
    fresh = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    ctx.dependency_graph.add_edge(CUST, WL, kind="read", rule_id="new", version=1)
    assert not ctx.is_current(fresh), "字段 dependency_version 依赖图变化后旧结果未失效"


def check_experiment_i():
    ctx = base_experiment_context()
    ctx.assume(CUST, "li")
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    worlds = all_four_combos()
    assert result.records and all(record.fixed.get(CUST) == "li" for record in result.records), \
        "字段 assumption_fixed 假设未进入条件记录 fixed"
    matched_count = 0
    for full in worlds:
        matches = [record for record in result.records if ctx.matches(record, full)]
        if full[CUST] == "li":
            assert len(matches) == 1, "字段 assumption_scope 相容完整世界未恰好匹配一次"
            matched_count += 1
        else:
            assert len(matches) == 0, "字段 assumption_scope 违反假设的世界被记录覆盖"
    assert matched_count == 8 and result.condition_records == 2 and result.complete_worlds == 8, \
        f"字段 assumption_scope 假设后相容世界数或记录共享错误：{matched_count}/{result.condition_records}"
    other = AttributeAddress("other-constrained", "location")
    impossible = AnalysisContext("unrelated-constraint", runtime=micro_runtime(), rule_dependencies=[custody_dep()])
    for domain in (Domain.enumeration(("dock", "warehouse")),):
        impossible.add_variable(other, domain)
        impossible.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    from simulation.dependency import CandidateRestriction
    impossible.add_constraint(CandidateRestriction(other, ("dock",)))
    impossible.add_constraint(CandidateRestriction(other, ("warehouse",)))
    unrelated = impossible.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert unrelated.value_state == ValueState.UNSATISFIABLE and unrelated.global_consistency == "no-global-compatible" and \
        unrelated.coverage_complete is False and unrelated.records == (), \
        f"字段 global_consistency 无关变量无解约束仍宣称完整：{unrelated.value_state} {unrelated.global_consistency}"


def check_experiment_j():
    ctx = AnalysisContext("origin", runtime=micro_runtime(), origin_id="world-A")
    origin_cust = AttributeAddress("lamp", "custodian", origin_id="world-A")
    origin_zl = AttributeAddress("zhao", "location", origin_id="world-A")
    ctx.add_variable(origin_cust, Domain.enumeration(("li", "zhang")))
    ctx.add_variable(origin_zl, Domain.enumeration(("dock", "warehouse")))
    observed = ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                        event_dependency=custody_dep())
    assert origin_zl in observed.expanded_addresses and origin_zl in observed.records[0].fixed, \
        "字段 origin_stage 非默认 origin_id 观察变量被漏掉"
    stage_address = AttributeAddress("wang", "location", stage="t5", origin_id="world-A")
    ctx.add_variable(stage_address, Domain.enumeration(("dock", "warehouse")))
    staged = ctx.resolve(stage_address)
    assert staged.value_state == ValueState.DEFERRED and stage_address.stage == "t5", "字段 stage_isolation 阶段变量解析错误"
    future_stage = AttributeAddress("wang", "location", stage="t6", origin_id="world-A")
    ctx.add_variable(future_stage, Domain.enumeration(("dock", "warehouse")))
    stage_event = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep(), stage="t5")
    assert stage_address in stage_event.expanded_addresses and future_stage not in stage_event.expanded_addresses, \
        "字段 stage_isolation 阶段事件展开混入其他阶段变量"
    wrong_dep = RuleDependency("wrong-rule", 99, "custody_transfer", ("custodian",), ("custodian",), True)
    bad = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=wrong_dep)
    assert bad.value_state == ValueState.UNSUPPORTED and bad.coverage_complete is False and not bad.records, \
        "字段 rule_identity 错误规则身份或版本仍返回完整结果"
    graph = DependencyGraph()
    graph.add_edge(origin_cust, origin_cust, kind="read")
    assert graph.has_cycle() and len(graph.cycles()[0]) == 1, "字段 self_loop 单节点自循环未检测"


def check_experiment_k():
    ctx = base_experiment_context()
    past = EventProposal(event_id="ev-past", event_type="custody_transfer", actor="li",
        participants=(("receiver", "wang"),), objects=("lamp",), at=4, location="dock", origin="test")
    pr03 = ExecutionEngine(micro_runtime(), rules=[CustodyTransferRule()])
    assert pr03.validate(past).verdict == "rejected"
    lazy = ctx.evaluate_event(CustodyTransferRule(), past, dependency=custody_dep())
    assert lazy.records and all(r.outcome["verdict"] == "rejected" for r in lazy.records), \
        "字段 pr03_time_parity 过去事件在 PR06 被判合法"

    class MixedRule(EventRule):
        rule_id = "mixed"
        event_type = "custody_transfer"
        read_axes = ("custodian",)
        write_axes = ("custodian",)
        input_spec = "Both 与 False 优先级测试"
        def check_inputs(self, proposal):
            return (ConditionResult("false", Status.FALSE), ConditionResult("both", Status.BOTH))
        def preconditions(self, proposal, world):
            return ()
        def effects(self, proposal, world):
            return ()
    mixed_engine = ExecutionEngine(micro_runtime(), rules=[MixedRule()])
    mixed_dep = RuleDependency.from_event_rule(MixedRule(), complete=True)
    mixed = AnalysisContext("mixed", runtime=micro_runtime(), rule_dependencies=[mixed_dep])
    mixed_result = mixed.evaluate_event(MixedRule(), proposal(), dependency=mixed_dep)
    assert mixed_engine.validate(proposal()).verdict == mixed_result.records[0].outcome["verdict"] == "conflict", \
        "字段 four_value_priority Both 与 False 汇总优先级不同于 PR03"

    for full in all_four_combos():
        world = micro_world()
        base_support = world.attributes[("location", "lamp")].candidates[0].support
        world.attributes[("custodian", "lamp")] = Attribute("custodian", "lamp", (Candidate(full[CUST], support=base_support),))
        for address in (WL, ZL, UL):
            if address.attribute == "location" and address.entity_id in world.entities:
                world.attributes[(address.attribute, address.entity_id)] = Attribute(
                    "location", address.entity_id, (Candidate(full[address], support=base_support),))
        concrete_rt = create_runtime(world)
        concrete_rt.advance_clock(5)
        expected = ExecutionEngine(concrete_rt, rules=[CustodyTransferRule()]).validate(proposal()).verdict
        matches = [r for r in ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep()).records
                   if all(full.get(k) == v for k, v in r.fixed.items())]
        assert matches and all(r.outcome["verdict"] == expected for r in matches), \
            f"字段 pr03_parity PR03 与 PR06 对具体世界合法性不同：{expected} vs {matches}"


def check_d26():
    from simulation.dependency import EvidenceMerger
    ctx = base_experiment_context()
    assert isinstance(ctx.merger, EvidenceMerger), "字段 merger 上下文未暴露统一证据合并器"

    # 事件 world 读取路径：地址 CUST、assignment 含 CUST="li"、结果字段 deliverer_is_custodian 与 verdict
    merge_calls = []
    original_merge = ctx.merger.merge
    def traced_merge(spec, assignment=None):
        merged = original_merge(spec, assignment)
        merge_calls.append((spec.address, dict(assignment or {}), merged.value, merged.value_state))
        return merged
    ctx.merger.merge = traced_merge
    event = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    li_records = [r for r in event.records if r.fixed.get(CUST) == "li" and r.fixed.get(WL) == "dock"]
    assert li_records and all(r.outcome["verdict"] == "valid" for r in li_records), \
        "字段 event_world_verdict CUST 候选合并结果未决定事件合法性 verdict"
    assert any(addr == CUST and a.get(CUST) == "li" and value == "li"
               for addr, a, value, _ in merge_calls), \
        "字段 merger_read CUST 未以对应候选赋值调用统一合并层"
    zhang_records = [r for r in event.records if r.fixed.get(CUST) == "zhang"]
    assert zhang_records and all(r.outcome["verdict"] == "rejected" for r in zhang_records), \
        "字段 event_world_verdict 非保管人候选未被事件条件判定 False"

    # 观察读取路径：地址 ZL、assignment 含 ZL="dock"、结果字段 observations["zhao"] 与 observation_status
    merge_calls.clear()
    observed = ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                        event_dependency=custody_dep())
    zhao_sees = [r for r in observed.records
                 if r.fixed.get(ZL) == "dock" and r.fixed.get(CUST) == "li" and r.fixed.get(WL) == "dock"]
    assert zhao_sees and all(r.outcome["observations"]["zhao"] is True and
                             r.outcome["observation_status"]["zhao"] == Status.TRUE.value
                             for r in zhao_sees), \
        "字段 observation_field 赵六候选位置在码头时未决定观察结果字段"
    assert any(addr == ZL and a.get(ZL) == "dock" and value == "dock"
               for addr, a, value, _ in merge_calls), \
        "字段 merger_read 观察者赵六位置未通过指定地址的合并结果读取"
    zhao_away = [r for r in observed.records if r.fixed.get(ZL) == "warehouse" and r.fixed.get(CUST) == "li"]
    assert zhao_away and all(r.outcome["observations"]["zhao"] is False for r in zhao_away), \
        "字段 observation_field 赵六在仓库时观察结果字段应为 False"

    # 单属性解析路径：指定地址 CUST 的 negative_values 必须决定 candidates 字段
    neg_ctx = AnalysisContext("negative-merge", runtime=micro_runtime())
    neg_ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")), negative_values=("zhang",))
    neg_calls = []
    neg_orig = neg_ctx.merger.merge
    neg_ctx.merger.merge = lambda spec, assignment=None: (
        neg_calls.append(spec.address) or neg_orig(spec, assignment))
    assert neg_ctx.resolve(CUST).candidates == ("li",) and CUST in neg_calls, \
        "字段 resolve_field 单属性解析的候选结果未由合并层决定"

    # 匹配路径：指定地址 ZL（不在 record.fixed 内）的明确否定必须决定 matches 结果
    mctx = base_experiment_context()
    mctx.add_variable(ZL, Domain.open_unknown(), negative_values=("warehouse",))
    mresult = mctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert mresult.records and all(ZL not in r.fixed for r in mresult.records), \
        "字段 fixture ZL 不应进入合法性条件记录 fixed"
    mcalls = []
    m_orig = mctx.merger.merge
    def m_traced(spec, assignment=None):
        mcalls.append(spec.address)
        return m_orig(spec, assignment)
    mctx.merger.merge = m_traced
    sample = next(r for r in mresult.records if r.fixed.get(CUST) == "li")
    good = {CUST: "li", WL: sample.fixed[WL], ZL: "dock", UL: "dock"}
    bad = {**good, ZL: "warehouse"}
    assert mctx.matches(sample, good) is True and ZL in mcalls, \
        "字段 match_path matches 未对非 fixed 地址 ZL 调用合并层"
    assert mctx.matches(sample, bad) is False, \
        "字段 match_result 违反 ZL 明确否定的完整世界被 matches 接受"

    negative_ctx = AnalysisContext("negative-merge-direct", runtime=micro_runtime())
    negative_ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")), negative_values=("zhang",))
    merged = negative_ctx.merger.merge(negative_ctx._specs[CUST], assignment={CUST: "zhang"})
    assert merged.evidence_status is Status.BOTH and merged.value is None, \
        "字段 evidence_merge 候选赋值与明确否定冲突时未产生 Both"
    hard_ctx = AnalysisContext("hard-merge", runtime=micro_runtime())
    hard_address = AttributeAddress("lamp", "location")
    hard_ctx.add_variable(hard_address, Domain.enumeration(("dock", "warehouse")), base_value="dock")
    hard_merged = hard_ctx.merger.merge(hard_ctx._specs[hard_address], assignment={hard_address: "warehouse"})
    assert hard_merged.evidence_status is Status.BOTH and hard_merged.value is None, \
        "字段 evidence_merge 候选赋值直接覆盖了硬证据"
    from simulation.dependency.context import _ContextWorld
    hard_world = _ContextWorld(hard_ctx, {hard_address: "warehouse"}, [])
    assert hard_world.effective("location", "lamp").base_status is Status.BOTH, \
        "字段 unified_merge 事件 world 未使用统一合并结果"


def _support_evidence(eid, when_sort=1.0):
    return Evidence(kind=EvidenceKind.EVENT, card_id=eid, rel=f"{eid}.md", digest="d",
                    card_status="canon", source_field="object", event_kind="destroy",
                    when=when_sort, when_sort=when_sort, ordering=Ordering.WHEN_SORT)


def handover_world(*, destroy=False):
    from simulation.evidence import Claim, Existence
    world = micro_world()
    base_ev = world.attributes[("location", "lamp")].candidates[0].support
    world.attributes[("custodian", "lamp")] = Attribute("custodian", "lamp", (Candidate("li", support=base_ev),))
    world.attributes[("location", "wang")] = Attribute("location", "wang", (Candidate("dock", support=base_ev),))
    if destroy:
        end_ev = _support_evidence("ev-destroy-lamp", when_sort=2.0)
        world.existences["lamp"] = Existence("lamp", end=(end_ev,), ended=Claim("ended", support=(end_ev,)))
    return world


def check_experiment_l():
    from simulation.dependency.context import _ContextWorld
    from simulation.execution.effective import EffectiveWorld

    control_rt = create_runtime(handover_world(destroy=False))
    control_rt.advance_clock(5)
    assert ExecutionEngine(control_rt, rules=[CustodyTransferRule()]).validate(proposal()).verdict == "valid", \
        "字段 fixture 未销毁对照世界交接本应为 valid"

    world = handover_world(destroy=True)
    rt = create_runtime(world)
    rt.advance_clock(5)
    assert EffectiveWorld(rt).existence_of("lamp")[0] is Status.FALSE, \
        "字段 fixture EffectiveWorld 已销毁铜灯存在性应为 False"
    assert ExecutionEngine(rt, rules=[CustodyTransferRule()]).validate(proposal()).verdict == "rejected"

    exist_lamp = AttributeAddress("lamp", "existence")

    # 变量注册恢复已销毁实体：base_value=True 拒绝，Domain.single(True) 也不能改变 False
    reg_ctx = AnalysisContext("exist-reg", runtime=rt, rule_dependencies=[custody_dep()])
    try:
        reg_ctx.add_variable(exist_lamp, Domain.boolean(), base_value=True)
    except EvidenceConflictError:
        pass
    else:
        raise AssertionError("字段 existence_register base_value=True 恢复了已销毁铜灯")
    reg_ctx.add_variable(exist_lamp, Domain.single(True))
    reg_ctx.add_variable(CUST, Domain.enumeration(("li",)))
    assert reg_ctx.resolve(exist_lamp).value is False, \
        "字段 existence_resolve 候选单值 True 覆盖了已销毁存在状态"
    reg_result = reg_ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert reg_result.records and all(r.outcome["verdict"] == "rejected" for r in reg_result.records), \
        "字段 existence_event 候选注册后已销毁铜灯仍获得交接资格"
    assert all(dict(r.outcome["conditions"]).get("item_exists") == "False"
               for r in reg_result.records), "字段 existence_condition item_exists 未继承 False"

    # 假设恢复已销毁实体：必须拒绝
    assume_ctx = AnalysisContext("exist-assume", runtime=rt, rule_dependencies=[custody_dep()])
    assume_ctx.add_variable(exist_lamp, Domain.boolean())
    try:
        assume_ctx.assume(exist_lamp, True)
    except EvidenceConflictError:
        pass
    else:
        raise AssertionError("字段 existence_assume 假设 True 恢复了已销毁铜灯")
    assume_ctx.assume(exist_lamp, False)
    ok_result = assume_ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert ok_result.records and all(r.outcome["verdict"] == "rejected" for r in ok_result.records), \
        "字段 existence_assume 假设 False 后交接仍被判合法"

    # 未注册存在变量时也必须直接继承 EffectiveWorld.existence_of 的四值（含 Both 不退化成 Unknown）
    plain_ctx = AnalysisContext("exist-plain", runtime=rt, rule_dependencies=[custody_dep()])
    plain = plain_ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert plain.records and all(r.outcome["verdict"] == "rejected" for r in plain.records) and \
        all(dict(r.outcome["conditions"])["item_exists"] == "False" for r in plain.records), \
        "字段 existence_inherit 未注册变量时未继承 EffectiveWorld 存在性"

    from simulation.evidence import Existence as ExistenceRec
    both_ev = _support_evidence("ev-conflict-ex", when_sort=3.0)
    both_neg = Evidence(kind=EvidenceKind.ASSERTION, card_id="n-ex", rel="n-ex.md", digest="d",
                        card_status="canon", source_field="destroy", event_kind="destroy",
                        when=3.0, when_sort=3.0, ordering=Ordering.WHEN_SORT)
    from simulation.evidence import Claim as ClaimRec
    w_both = micro_world()
    w_both.existences["lamp"] = ExistenceRec(
        "lamp", created=ClaimRec("created", support=(both_ev,), negation=(both_neg,)))
    rt_both = create_runtime(w_both)
    rt_both.advance_clock(5)
    assert EffectiveWorld(rt_both).existence_of("lamp")[0] is Status.BOTH
    both_ctx = AnalysisContext("exist-both", runtime=rt_both)
    assert _ContextWorld(both_ctx, {}, []).existence_of("lamp")[0] is Status.BOTH, \
        "字段 existence_both 未注册变量的存在 Both 被降级为 Unknown"


def check_experiment_m():
    world = handover_world(destroy=False)
    rt = create_runtime(world)
    rt.advance_clock(5)
    manager = HistoryManager(mode="research")
    branch = manager.create_root(rt, history_id="m", execution_rules=[CustodyTransferRule()])
    ctx = AnalysisContext(str(branch.history_id), runtime=branch.runtime, rule_dependencies=[custody_dep()])
    ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    ctx.add_variable(WL, Domain.enumeration(("dock", "warehouse")))
    ctx.add_variable(ZL, Domain.enumeration(("dock", "warehouse")))
    ctx.assume(CUST, "li")
    ctx.assume(WL, "dock")
    before = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert before.records and all(r.fixed.get(CUST) == "li" for r in before.records)
    committed = branch.execute_event(proposal())
    assert committed.status == "Committed", f"字段 fixture 正式交接未提交：{committed.reasons}"
    assert ctx.resolve(CUST).value == "wang", "字段 domain_time 正式交接后新保管人应为王五"

    # 旧记录跨运行时版本拒绝匹配（即使完整世界满足旧假设）
    world_old_li = {CUST: "li", WL: "dock", ZL: "dock", UL: "dock"}
    assert all(not ctx.matches(r, world_old_li) for r in before.records), \
        "字段 record_stale_token 旧记录在世界推进后仍跨版本匹配"

    after = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert after.coverage_complete is False or after.records, "字段 stale_assumption 查询无有效输出"
    assert all(r.fixed.get(CUST) != "li" and all(a != CUST for a, _ in r.assumptions)
               for r in after.records), "字段 stale_assumption 新记录仍携带推进前旧假设 CUST=li"
    world_wang = {CUST: "wang", WL: "dock", ZL: "dock", UL: "dock"}
    assert all(ctx.matches(r, world_wang) for r in after.records), \
        "字段 domain_temporal 正式事件产生旧值域外王五时新记录匹配失败"
    assert not any(ctx.matches(r, world_old_li) for r in after.records), \
        "字段 domain_temporal 新记录错误匹配了旧保管人李成的世界"

    # 全新上下文注册旧时点候选域（不含王五）：matches 不能把非类型候选域当永久类型约束
    fresh_ctx = AnalysisContext("fresh-after", runtime=branch.runtime, rule_dependencies=[custody_dep()])
    fresh_ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    fresh_ctx.add_variable(WL, Domain.enumeration(("dock", "warehouse")))
    fresh = fresh_ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert fresh.coverage_complete is True and fresh.records, "字段 domain_temporal 域外硬值查询未完整覆盖"
    assert all(fresh_ctx.matches(r, world_wang) for r in fresh.records), \
        "字段 domain_temporal matches 因王五不在旧时点候选域而拒绝匹配"
    assert not any(fresh_ctx.matches(r, world_old_li) for r in fresh.records), \
        "字段 domain_temporal 硬证据王五被旧候选李成覆盖"

    # 上下文约束版本变化后旧记录同样拒绝匹配
    other = AttributeAddress("other-m", "x")
    fresh_ctx.add_variable(other, Domain.boolean())
    version_result = fresh_ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    rec = version_result.records[0]
    full_other = {CUST: "wang", WL: "dock", other: True}
    assert fresh_ctx.matches(rec, full_other) is True, "字段 fixture 版本变化前同上下文记录应可匹配"
    fresh_ctx.add_constraint(CandidateRestriction(other, (True,)))
    assert fresh_ctx.matches(rec, full_other) is False, \
        "字段 record_stale_context 上下文版本变化后旧记录仍跨版本匹配"

    # 仅推进运行时时钟（不改变 _version 与 CUST 硬值），隔离验证 runtime_token 跨版本拒绝
    zl_obs_rec = next(r for r in ctx.evaluate_observation(
        visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
        event_dependency=custody_dep()).records if r.fixed.get(ZL) == "dock")
    pre_clock_token = ctx._runtime_token()
    world_after_clock = {CUST: "wang", WL: "dock", ZL: "dock"}
    assert ctx.matches(zl_obs_rec, world_after_clock) is True, \
        "字段 fixture 时钟推进前旧记录与该完整世界本应匹配"
    branch.runtime.advance_clock(6)
    assert ctx._runtime_token() != pre_clock_token, "字段 fixture 推进时钟必须改变 runtime_token"
    assert ctx.matches(zl_obs_rec, world_after_clock) is False, \
        "字段 record_stale_token 仅时钟推进后旧记录仍跨 runtime_token 匹配"


def check_experiment_n():
    # 无关变量空值域：完整世界数为 0，不得宣称完整覆盖
    ctx = base_experiment_context()
    empty_addr = AttributeAddress("void", "location")
    ctx.add_variable(empty_addr, Domain.empty())
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert result.complete_worlds == 0 and result.coverage_complete is False and result.records == (), \
        f"字段 empty_domain 无关空值域仍报告非零世界或完整覆盖：{result.complete_worlds}/{result.coverage_complete}"
    assert result.global_consistency == "no-global-compatible" and \
        result.value_state == ValueState.UNSATISFIABLE, \
        f"字段 empty_domain 空值域全局状态错误：{result.value_state}/{result.global_consistency}"

    # 候选被明确否定全部排除：完整世界数为 0
    neg_ctx = base_experiment_context()
    neg_addr = AttributeAddress("neg-all", "location")
    neg_ctx.add_variable(neg_addr, Domain.enumeration(("dock", "warehouse")),
                         negative_values=("dock", "warehouse"))
    assert neg_ctx.resolve(neg_addr).value_state == ValueState.UNSATISFIABLE
    neg_result = neg_ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert neg_result.complete_worlds == 0 and neg_result.coverage_complete is False and \
        neg_result.global_consistency == "no-global-compatible", \
        f"字段 negative_all_excluded 候选全否定后仍报告世界 {neg_result.complete_worlds}"

    # 相关变量自身为空值域：完整世界数为 0，Unsatisfiable，不能报 Resolved 或完整覆盖
    rel_empty = base_experiment_context()
    rel_empty.add_variable(CUST, Domain.empty())
    rel_result = rel_empty.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert rel_result.complete_worlds == 0 and rel_result.value_state == ValueState.UNSATISFIABLE and \
        rel_result.coverage_complete is False and rel_result.records == (), \
        f"字段 relevant_empty_domain 相关空值域结果错误：{rel_result.value_state}/{rel_result.complete_worlds}"

    # 既有无关矛盾约束反例同步核对 complete_worlds 字段为 0
    other = AttributeAddress("other-n", "location")
    impossible = AnalysisContext("unrelated-n", runtime=micro_runtime(), rule_dependencies=[custody_dep()])
    impossible.add_variable(other, Domain.enumeration(("dock", "warehouse")))
    impossible.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    impossible.add_constraint(CandidateRestriction(other, ("dock",)))
    impossible.add_constraint(CandidateRestriction(other, ("warehouse",)))
    u_result = impossible.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert u_result.complete_worlds == 0 and u_result.coverage_complete is False and u_result.records == (), \
        "字段 global_zero_worlds 无关矛盾约束完整世界数未归零"


def check_experiment_o():
    # 观察者位置 Both：独立保留 Both，不裁决成 False（不可观察）
    both_ctx = base_experiment_context()
    both_ctx.add_variable(CUST, Domain.single("li"), base_value="li")
    both_ctx.add_variable(WL, Domain.single("dock"), base_value="dock")
    both_ctx.add_variable(ZL, Domain.enumeration(("dock", "warehouse")), evidence_status=Status.BOTH)
    both_obs = both_ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                             event_dependency=custody_dep())
    assert both_obs.records and all(r.outcome["verdict"] == "valid" for r in both_obs.records), \
        "字段 fixture 观察者位置 Both 不应阻止事件本身合法"
    assert all(r.outcome["observation_status"]["zhao"] == Status.BOTH.value and
               r.outcome["observations"]["zhao"] is None for r in both_obs.records), \
        f"字段 observer_both 观察者位置 Both 被裁决为不可观察：{[r.outcome['observation_status'] for r in both_obs.records]}"

    # 观察者位置 Unknown（未注册变量且运行期无位置）：独立保留 Unknown，不是 False
    unknown_ctx = AnalysisContext("obs-unknown", runtime=micro_runtime(), rule_dependencies=[custody_dep()])
    unknown_ctx.add_variable(CUST, Domain.single("li"), base_value="li")
    unknown_ctx.add_variable(WL, Domain.single("dock"), base_value="dock")
    unknown_obs = unknown_ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                                   event_dependency=custody_dep())
    assert unknown_obs.records and all(r.outcome["verdict"] == "valid" for r in unknown_obs.records)
    assert all(r.outcome["observation_status"]["zhao"] == Status.UNKNOWN.value and
               r.outcome["observations"]["zhao"] is None for r in unknown_obs.records), \
        f"字段 observer_unknown 观察者位置 Unknown 被裁决为不可观察：{[r.outcome for r in unknown_obs.records]}"

    # 观察者位置确定不在现场：明确 False
    away_ctx = base_experiment_context()
    away_ctx.add_variable(CUST, Domain.single("li"), base_value="li")
    away_ctx.assume(ZL, "warehouse")
    away_obs = away_ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                             event_dependency=custody_dep())
    assert away_obs.records and all(r.outcome["observation_status"]["zhao"] == Status.FALSE.value and
                                    r.outcome["observations"]["zhao"] is False for r in away_obs.records), \
        "字段 observer_false 确定不在现场的观察结果应为 False"


def check_experiment_p():
    cust_a = AttributeAddress("lamp", "custodian", origin_id="world-A")
    wl_a = AttributeAddress("wang", "location", origin_id="world-A")
    zl_a = AttributeAddress("zhao", "location", origin_id="world-A")
    zl_b = AttributeAddress("zhao", "location", origin_id="world-B")
    ctx_a = AnalysisContext("origin-A", runtime=micro_runtime(), origin_id="world-A",
                            rule_dependencies=[custody_dep()])
    ctx_a.add_variable(cust_a, Domain.enumeration(("li", "zhang")))
    ctx_a.add_variable(wl_a, Domain.enumeration(("dock", "warehouse")))
    ctx_a.add_variable(zl_a, Domain.single("warehouse"))
    ctx_a.add_variable(zl_b, Domain.single("dock"))
    obs_a = ctx_a.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                       event_dependency=custody_dep())
    assert zl_a in obs_a.expanded_addresses and zl_b not in obs_a.expanded_addresses and \
        all(zl_b not in r.fixed for r in obs_a.records), \
        "字段 origin_relevance 事件/观察初始变量混入了其他来源的变量"
    from simulation.dependency.context import _ContextWorld
    assert _ContextWorld(ctx_a, {zl_a: "warehouse", zl_b: "dock"}, []).effective("location", "zhao").value == "warehouse", \
        "字段 origin_address_match world-A 上下文读到了其他来源位置"

    # 同上下文注册 world-A、world-B 与显式 world-C 上下文：来源缺失时禁止排序回退到 world-A
    ctx_c = AnalysisContext("origin-C", runtime=micro_runtime(), origin_id="world-C",
                            rule_dependencies=[custody_dep()])
    ctx_c.add_variable(zl_a, Domain.enumeration(("warehouse",)), base_value="warehouse")
    ctx_c.add_variable(zl_b, Domain.enumeration(("dock",)), base_value="dock")
    c_read = _ContextWorld(ctx_c, {zl_a: "warehouse", zl_b: "dock"}, []).effective("location", "zhao")
    assert c_read.value is None and c_read.base_status is Status.UNKNOWN, \
        f"字段 origin_no_sorted_fallback world-C 来源缺失时按排序回退到了其他来源：{c_read.value}"

    # 事件变量初始筛选也只取本来源：ctx_c 展开不应包含 ZL_A 或 ZL_B
    ctx_c.add_variable(AttributeAddress("lamp", "custodian", origin_id="world-C"), Domain.single("li"))
    ev_c = ctx_c.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert zl_a not in ev_c.expanded_addresses and zl_b not in ev_c.expanded_addresses and \
        all(zl_a not in r.fixed and zl_b not in r.fixed for r in ev_c.records), \
        "字段 origin_event_isolation 事件展开混入了非本来源地址"

    # matches 元组键解析不得跨来源排序回退
    r0 = obs_a.records[0]
    good_world = {cust_a: r0.fixed[cust_a], wl_a: r0.fixed[wl_a], zl_a: "warehouse", zl_b: "dock"}
    assert ctx_a.matches(r0, good_world) is True, "字段 fixture origin matches 正向应通过"
    tuple_world = {("custodian", "lamp"): r0.fixed[cust_a], ("location", "wang"): r0.fixed[wl_a],
                   ("location", "zhao"): "dock"}
    assert ctx_a.matches(r0, tuple_world) is False, \
        "字段 origin_tuple_match matches 元组键把 zhao 映射到了其他来源值"


def check_experiment_q():
    # 全局相容性未验证路径：实际事件求值必须等于报告计数（且不应做丢弃式求值）
    u1, u2, u3 = (AttributeAddress(f"budget-g-{i}", "flag") for i in range(3))
    ctx = base_experiment_context()
    ctx.add_variable(CUST, Domain.single("li"), base_value="li")
    ctx.add_variable(WL, Domain.single("dock"), base_value="dock")
    for u in (u1, u2, u3):
        ctx.add_variable(u, Domain.boolean())
    ctx.add_constraint(AllowedCombinations(tuple(
        {u1: a, u2: b, u3: c} for a in (True, False) for b in (True, False) for c in (True, False)
        if not (a and b and c))))
    real_calls = []
    original_outcome = ctx._event_outcome
    def counted_outcome(*args, **kwargs):
        real_calls.append(1)
        return original_outcome(*args, **kwargs)
    ctx._event_outcome = counted_outcome
    unverified = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep(), budget=2)
    assert unverified.global_consistency == "unverified" and unverified.coverage_complete is False, \
        f"字段 fixture 预算内约束组合未覆盖应进入全局未验证：{unverified.global_consistency}"
    assert len(real_calls) == unverified.event_evaluations == unverified.evaluation_calls, \
        f"字段 evaluation_counter 全局未验证实际求值 {len(real_calls)} 次却报告 {unverified.event_evaluations}"
    assert unverified.condition_records == len(unverified.records)

    # 覆盖提前退出、规则拒绝、正常求值各路径的真实调用计数一致
    for label, dep, budget, trigger in (
            ("zero-budget", custody_dep(), 0, "event"),
            ("incomplete-dep", custody_dep(complete=False), None, "event"),
            ("normal", custody_dep(), None, "event"),
            ("normal-obs", custody_dep(), None, "observation")):
        calls = []
        ctx2 = base_experiment_context()
        orig = ctx2._event_outcome
        def wrap(*args, _calls=calls, _orig=orig, **kwargs):
            _calls.append(1)
            return _orig(*args, **kwargs)
        ctx2._event_outcome = wrap
        if trigger == "event":
            r = ctx2.evaluate_event(CustodyTransferRule(), proposal(), dependency=dep, budget=budget)
        else:
            r = ctx2.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",),
                                          event_dependency=dep, budget=budget)
        assert len(calls) == r.event_evaluations == r.evaluation_calls, \
            f"字段 evaluation_counter {label} 实际求值 {len(calls)} 与报告 {r.event_evaluations} 不符"
        assert r.condition_records == len(r.records) and r.metrics["event_evaluations"] == len(calls), \
            f"字段 evaluation_counter {label} 条件记录或 metrics 计数不一致"


def check_experiment_r():
    ctx = base_experiment_context()
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    rec = result.records[0]
    assert isinstance(rec.outcome["effects"], tuple) and isinstance(rec.outcome["effects"][0], tuple) and \
        isinstance(rec.outcome["conditions"], tuple) and isinstance(rec.outcome["conditions"][0], tuple), \
        "字段 deep_freeze 条件与效果内部仍为可变列表"

    for mutate in (
            lambda: operator.setitem(rec.outcome, "legal", False),
            lambda: operator.setitem(rec.outcome["effects"], 0, ("x", "y", "z")),
            lambda: operator.setitem(rec.outcome["effects"][0], 0, "x"),
            lambda: operator.setitem(rec.outcome["conditions"][0], 1, "Tampered"),
            lambda: operator.setitem(rec.fixed, CUST, "zhang"),
            lambda: operator.setitem(rec.assumptions, 0, ("x", "y"))):
        try:
            mutate()
        except TypeError:
            pass
        else:
            raise AssertionError("字段 deep_freeze 条件记录嵌套结构可被修改")

    obs = ctx.evaluate_observation(visibility_rule(), CustodyTransferRule(), proposal(), ("zhao",))
    obs_rec = obs.records[0]
    try:
        obs_rec.outcome["observations"]["zhao"] = False
    except TypeError:
        pass
    else:
        raise AssertionError("字段 deep_freeze observations 字典仍可修改")

    snapshot_dict = rec.to_dict()
    snapshot_dict["outcome"]["effects"].append(["mutated", "x", "y"])
    snapshot_dict["outcome"]["conditions"][0][1] = "Tampered"
    fresh_again = rec.to_dict()
    assert ["mutated", "x", "y"] not in fresh_again["outcome"]["effects"] and \
        fresh_again["outcome"]["conditions"][0][1] != "Tampered", \
        "字段 to_dict 深拷贝 to_dict 返回的嵌套修改污染了原条件记录"
    try:
        result.records = ()
    except Exception:
        pass
    else:
        raise AssertionError("字段 frozen_result QueryResult 字段可被整体替换")

def check_p14():
    extra = AttributeAddress("unrelated-item", "location")
    snapshots = []
    for values in (("dock", "warehouse"), ("warehouse", "dock")):
        ctx = base_experiment_context()
        ctx.add_variable(extra, Domain.enumeration(values))
        ctx.add_constraint(CandidateRestriction(extra, ("warehouse",)))
        res = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
        assert res.value_state == ValueState.RESOLVED and res.coverage_complete is True and \
            res.complete_worlds == 16 and res.condition_records > 0, \
            f"字段 perm14_independent 无关受约束变量排列改变覆盖结论：{values} -> {res.value_state}/{res.coverage_complete}/{res.complete_worlds}"
        for r in res.records:
            full = {CUST: r.fixed[CUST], WL: r.fixed[WL], extra: "warehouse"}
            assert ctx.matches(r, {**full, ZL: "dock", UL: "dock"}) is True
        snapshots.append([(dict(r.fixed), r.to_dict()["outcome"]) for r in res.records])
    assert snapshots[0] == snapshots[1], "字段 perm14_independent 调换候选顺序改变了条件记录集合"

    # 多跳约束链回溯后的补全同样不能退化成候选首值
    u1 = AttributeAddress("chain-1", "v")
    u2 = AttributeAddress("chain-2", "v")
    for v1, v2 in ((("a", "b"), ("x", "y")), (("b", "a"), ("y", "x"))):
        ctx2 = base_experiment_context()
        ctx2.add_variable(u1, Domain.enumeration(v1))
        ctx2.add_variable(u2, Domain.enumeration(v2))
        ctx2.add_constraint(AllowedCombinations(({u1: "b", u2: "y"}, {u1: "a", u2: "y"})))
        # 再加一条只允许 (a, y) 的收缩，迫使回溯跳过前两组候选
        ctx2.add_constraint(AllowedCombinations(({u1: "a", u2: "y"},)))
        r2 = ctx2.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
        assert r2.value_state == ValueState.RESOLVED and r2.coverage_complete is True, \
            f"字段 perm14_chain 链式约束回溯赋值未保留用于验证：{r2.value_state}"


def check_p15():
    q = AttributeAddress("q-empty", "flag")
    b = AttributeAddress("b-normal", "flag")
    ctx = AnalysisContext("p15-empty", runtime=micro_runtime())
    ctx.add_variable(q, Domain.empty())
    ctx.add_variable(b, Domain.boolean())
    assert ctx.resolve(q).value_state == ValueState.UNSATISFIABLE, "字段 p15_single 空值域单查应 Unsatisfiable"
    joint = ctx.resolve_joint((q, b))
    assert joint.value_state == ValueState.UNSATISFIABLE and joint.combinations == (), \
        f"字段 p15_joint 含空值域的联合查询返回了空赋值或可行组合：{joint.value_state}/{joint.combinations}"
    joint_single = ctx.resolve_joint((q,))
    assert joint_single.value_state == ValueState.UNSATISFIABLE and joint_single.combinations == (), \
        "字段 p15_joint 单空域联合查询未返回零组合"

    baseline = ctx.full_expansion_baseline(CustodyTransferRule(), proposal())
    assert baseline.complete_worlds == 0 and baseline.compatible_worlds == 0 and baseline.evaluation_calls == 0, \
        f"字段 p15_baseline 空值域完整基线三项计数未全为 0：{baseline}"

    # 原始四变量实验加一件空值域无关物品：完整基线不得出现 complete=0 而 compatible=8
    four = base_experiment_context()
    empty_extra = AttributeAddress("empty-extra", "location")
    four.add_variable(empty_extra, Domain.empty())
    b4 = four.full_expansion_baseline(CustodyTransferRule(), proposal())
    assert b4.complete_worlds == 0 and b4.compatible_worlds == 0 and b4.evaluation_calls == 0, \
        f"字段 p15_baseline 四变量加空域基线计数不一致：{b4}"

    # 全部候选被明确否定排除也等价于零候选
    all_neg = AnalysisContext("p15-neg", runtime=micro_runtime())
    all_neg.add_variable(q, Domain.enumeration(("a", "b")), negative_values=("a", "b"))
    jn = all_neg.resolve_joint((q,))
    assert jn.value_state == ValueState.UNSATISFIABLE and jn.combinations == (), \
        "字段 p15_neg_all 候选全否定后联合查询仍返回组合"
    bn = all_neg.full_expansion_baseline(CustodyTransferRule(), proposal())
    assert bn.complete_worlds == 0 and bn.compatible_worlds == 0 and bn.evaluation_calls == 0, \
        "字段 p15_neg_all 候选全否定基线计数未归零"

    # 数学单位元区分：没有任何需要展开的变量时恰有一个空赋值
    unit_ctx = AnalysisContext("p15-unit", runtime=micro_runtime())
    unit = unit_ctx.resolve_joint(())
    assert unit.value_state == ValueState.RESOLVED and unit.combinations == ({},), \
        f"字段 p15_unit 零变量联合查询未返回唯一空赋值：{unit}"


def _obs_world(zloc):
    world = handover_world(destroy=False)
    base_ev = world.attributes[("location", "lamp")].candidates[0].support
    if zloc == "dock" or zloc == "warehouse":
        world.attributes[("location", "zhao")] = Attribute(
            "location", "zhao", (Candidate(zloc, support=base_ev),))
    elif zloc == "both":
        alt_ev = (_support_evidence("ev-zloc-alt", when_sort=1.0),)
        world.attributes[("location", "zhao")] = Attribute(
            "location", "zhao", (Candidate("dock", support=base_ev), Candidate("warehouse", support=alt_ev)))
    return world


def _pr04_received_for_zhao(world, vis_rule, observer="zhao"):
    from simulation.cognition import CognitionEngine
    rt = create_runtime(world)
    rt.advance_clock(5)
    eng = CognitionEngine(rt, visibility_rules=[vis_rule])
    res = ExecutionEngine(rt, rules=[CustodyTransferRule()]).execute(proposal(), rt)
    assert res.status == "Committed", f"字段 fixture PR04 交接未提交：{res.reasons}"
    eng.sync()
    return len(eng.view_for(observer).observations) > 0


def check_p16():
    sight = visibility_rule()
    notice = VisibilityRule(rule_id="notice-zhao", event_type="custody_transfer",
        observation_type="public_notice", receiver_mode="audience", audience=("zhao",),
        require_same_location=False, visible_fields=("custodian",), label="公开公告")
    roles_no_loc = VisibilityRule(rule_id="roles-notify", event_type="custody_transfer",
        observation_type="notification", receiver_mode="roles", match_roles=("receiver",),
        require_same_location=False, visible_fields=("custodian",), label="角色通知")
    roles_loc = VisibilityRule(rule_id="roles-same-loc", event_type="custody_transfer",
        observation_type="witness", receiver_mode="roles", match_roles=("receiver",),
        require_same_location=True, visible_fields=("custodian",), label="同地角色观察")

    # PR04 实际执行 vs PR06 候选观察差分（对同一具体世界的未提交前状态求候选观察）
    for zloc in ("dock", "warehouse", None, "both"):
        w = _obs_world(zloc)
        for vis in (sight, notice, roles_no_loc, roles_loc):
            observer = "wang" if vis.receiver_mode == "roles" else "zhao"
            pr04_got = _pr04_received_for_zhao(w, vis, observer=observer)
            rt_lazy = create_runtime(w)
            rt_lazy.advance_clock(5)
            ctx = AnalysisContext("p16-diff", runtime=rt_lazy, rule_dependencies=[custody_dep()])
            obs = ctx.evaluate_observation(vis, CustodyTransferRule(), proposal(), (observer,),
                                           event_dependency=custody_dep())
            assert obs.records and obs.coverage_complete is True, \
                f"字段 p16_pr04_parity 具体世界 {zloc} 规则 {vis.rule_id} 候选观察未完整求值：{obs.value_state}"
            pr06_got = all(r.outcome["observations"][observer] is True for r in obs.records) or \
                any(r.outcome["observations"][observer] is True for r in obs.records)
            # 具体世界无候选未决时所有记录一致，取首条核对并确认全部一致
            flags = {r.outcome["observations"][observer] for r in obs.records}
            assert len(flags) == 1, "字段 p16_diff_deterministic 具体世界观察结果不应因无关分支变化"
            pr06_bool = obs.records[0].outcome["observations"][observer] is True
            assert pr06_bool == pr04_got, \
                f"字段 p16_pr04_parity zloc={zloc} 规则={vis.rule_id} PR04={pr04_got} PR06={pr06_bool} (status={obs.records[0].outcome['observation_status']})"
            del pr06_got

    # 非位置公告面对 Unknown / 开放未决 / Both 观察者位置仍应观察成功，且不展开、不合并 ZL
    for label, domain, extra_kw in (
            ("unknown-runtime", None, {}),
            ("open-domain", Domain.open_unknown(), {}),
            ("both-spec", Domain.enumeration(("dock", "warehouse")), {"evidence_status": Status.BOTH})):
        ctx = base_experiment_context()
        ctx.add_variable(CUST, Domain.single("li"), base_value="li")
        ctx.add_variable(WL, Domain.single("dock"), base_value="dock")
        if domain is not None:
            ctx.add_variable(ZL, domain, **extra_kw)
        obs_merges = []
        orig_merge = ctx.merger.merge
        ctx.merger.merge = lambda spec, assignment=None: (obs_merges.append(spec.address) or orig_merge(spec, assignment))
        orig_outcome = ctx._event_outcome
        in_outcome = []
        def scoped_outcome(*args, **kwargs):
            start = len(obs_merges)
            out = orig_outcome(*args, **kwargs)
            in_outcome.extend(obs_merges[start:])
            return out
        ctx._event_outcome = scoped_outcome
        res = ctx.evaluate_observation(notice, CustodyTransferRule(), proposal(), ("zhao",),
                                       event_dependency=custody_dep())
        assert res.value_state == ValueState.RESOLVED and res.coverage_complete is True and res.records and \
            all(r.outcome["observations"]["zhao"] is True and r.outcome["observation_status"]["zhao"] == "True"
                for r in res.records), \
            f"字段 p16_notice_{label} 不要求同地的公告被观察者位置拖成非 True：{res.value_state}/{[r.outcome['observation_status'] for r in res.records]}"
        assert ZL not in res.expanded_addresses and ZL not in in_outcome and \
            all(ZL not in r.fixed for r in res.records), \
            f"字段 p16_notice_no_dep_{label} 非位置公告仍展开或在观察求值中合并了观察者位置变量"

    # 不限制位置的角色通知：用不读接收者位置的事件规则隔离观察依赖，接收者位置开放也不展开
    from simulation.execution.rules import value_condition, EffectSpec
    class CustOnlyRule(EventRule):
        rule_id = "cust-only"
        version = 1
        event_type = "custody_transfer"
        read_axes = ("custodian",)
        write_axes = ("custodian",)
        input_spec = "cust-only test"
        def check_inputs(self, proposal):
            return ()
        def preconditions(self, proposal, world):
            return (value_condition("is-cust", world.effective("custodian", "lamp"), "li", "cust"),)
        def effects(self, proposal, world):
            return (EffectSpec("custodian", "lamp", "wang"),)
    role_ctx = AnalysisContext("roles-no-loc", runtime=micro_runtime(), origin_id="roles-origin")
    role_cust = AttributeAddress("lamp", "custodian", origin_id="roles-origin")
    role_wl = AttributeAddress("wang", "location", origin_id="roles-origin")
    role_ctx.add_variable(role_cust, Domain.single("li"))
    role_ctx.add_variable(role_wl, Domain.open_unknown())
    cust_only_dep = RuleDependency.from_event_rule(CustOnlyRule(), complete=True)
    r_obs = role_ctx.evaluate_observation(roles_no_loc, CustOnlyRule(), proposal(), ("wang",),
                                          event_dependency=cust_only_dep)
    assert r_obs.coverage_complete is True and r_obs.records and role_wl not in r_obs.expanded_addresses and \
        all(r.outcome["observations"]["wang"] is True for r in r_obs.records), \
        f"字段 p16_roles_no_loc 角色通知错误依赖了接收者位置：{r_obs.value_state}"

    # 对照：明确要求同地点的接收者观察仍需位置；现场目击开放域仍 Unsupported
    need_loc_notice = VisibilityRule(rule_id="aud-same-loc", event_type="custody_transfer",
        observation_type="witness", receiver_mode="audience", audience=("zhao",),
        require_same_location=True, visible_fields=("custodian",), label="需同地观众")
    ctx_req = base_experiment_context()
    ctx_req.add_variable(CUST, Domain.single("li"), base_value="li")
    ctx_req.add_variable(WL, Domain.single("dock"), base_value="dock")
    ctx_req.add_variable(ZL, Domain.open_unknown())
    req_res = ctx_req.evaluate_observation(need_loc_notice, CustodyTransferRule(), proposal(), ("zhao",),
                                           event_dependency=custody_dep())
    assert req_res.value_state == ValueState.UNSUPPORTED and req_res.coverage_complete is False, \
        "字段 p16_same_loc_required 要求同地点的观察在开放位置下仍应保守未验证"


def check_p17():
    from simulation.execution.effective import EffectiveWorld
    rt = create_runtime(handover_world(destroy=False))
    rt.advance_clock(5)
    assert EffectiveWorld(rt).existence_of("lamp")[0] is Status.TRUE, "字段 fixture 铜灯存在性应为 True"
    exist_lamp = AttributeAddress("lamp", "existence")

    # 有效证据 True：即使注册开放未知域或布尔域也固定存在，交接保持 Valid
    for domain in (Domain.open_unknown(), Domain.boolean()):
        ctx = AnalysisContext("exist-true", runtime=rt, rule_dependencies=[custody_dep()])
        ctx.add_variable(exist_lamp, domain)
        res_var = ctx.resolve(exist_lamp)
        assert res_var.value_state == ValueState.RESOLVED and res_var.value is True, \
            f"字段 p17_true_fixed 有效存在 True 未固定存在：{res_var.value_state}/{res_var.value}"
        ev = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
        assert ev.value_state == ValueState.RESOLVED and ev.coverage_complete is True and ev.records and \
            all(r.outcome["verdict"] == "valid" for r in ev.records) and exist_lamp not in ev.expanded_addresses, \
            f"字段 p17_true_handover 注册存在变量后交接资格被改变：{ev.value_state}/{[r.outcome['verdict'] for r in ev.records]}"

    true_ctx = AnalysisContext("exist-true-guard", runtime=rt)
    true_ctx.add_variable(exist_lamp, Domain.boolean())
    for fn in (lambda: true_ctx.add_variable(exist_lamp, Domain.boolean(), base_value=False),
               lambda: true_ctx.assume(exist_lamp, False)):
        try:
            fn()
        except EvidenceConflictError:
            pass
        else:
            raise AssertionError("字段 p17_true_guard 有效存在 True 被 base_value/assume False 覆盖")

    # 有效证据 Unknown：允许展开；显式 base_value=True 后固定为 True，False 不得成为候选或通过匹配
    w_unk = micro_world()
    w_unk.entities["other"] = Entity("other", "item", "other", "unconfirmed")
    rt_unk = create_runtime(w_unk)
    rt_unk.advance_clock(5)
    assert EffectiveWorld(rt_unk).existence_of("other")[0] is Status.UNKNOWN
    exist_other = AttributeAddress("other", "existence")
    u_ctx = AnalysisContext("exist-unknown-fixed", runtime=rt_unk, rule_dependencies=[custody_dep()])
    u_ctx.add_variable(exist_other, Domain.boolean(), base_value=True)
    u_var = u_ctx.resolve(exist_other)
    assert u_var.value_state == ValueState.RESOLVED and u_var.candidates == (True,), \
        f"字段 p17_unknown_base_value base_value=True 后仍保留多个候选：{u_var.candidates}"
    ev_u = u_ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert ev_u.records, "字段 fixture 存在变量匹配测试应有条件记录"
    rec = ev_u.records[0]
    assert u_ctx.matches(rec, {exist_other: True}) is True and u_ctx.matches(rec, {exist_other: False}) is False, \
        "字段 p17_unknown_match base_value=True 后 False 赋值仍能通过 matches"

    free_u = AnalysisContext("exist-unknown-free", runtime=rt_unk)
    free_u.add_variable(exist_other, Domain.boolean())
    jf = free_u.resolve_joint((exist_other,))
    assert jf.value_state == ValueState.RESOLVED and len(jf.combinations) == 2, \
        "字段 p17_unknown_expand 有效存在 Unknown 时未允许布尔候选展开"
    free_u.assume(exist_other, False)
    assert free_u.resolve(exist_other).value is False, "字段 p17_unknown_assume 存在 Unknown 时假设 False 未生效"

    # False 与 Both 复核对称性
    both_w = micro_world()
    ev1 = _support_evidence("ev-ex-b1", 1.0)
    ev2 = _support_evidence("ev-ex-b2", 1.0)
    from simulation.evidence import Claim, Existence
    both_w.existences["lamp"] = Existence("lamp", created=Claim("created", support=(ev1,), negation=(ev2,)))
    rt_both = create_runtime(both_w)
    rt_both.advance_clock(5)
    assert EffectiveWorld(rt_both).existence_of("lamp")[0] is Status.BOTH
    b_ctx = AnalysisContext("exist-both-fixed", runtime=rt_both)
    b_ctx.add_variable(exist_lamp, Domain.open_unknown())
    assert b_ctx.resolve(exist_lamp).value_state == ValueState.BOTH, "字段 p17_both 存在 Both 被候选覆盖"


def check_d27_rule_impl_engine_isolation_and_canonical_effects():
    import sys as _sys
    from dataclasses import replace as _replace
    from types import SimpleNamespace

    if str(ROOT / "simulation" / "tests") not in _sys.path:
        _sys.path.insert(0, str(ROOT / "simulation" / "tests"))
    import planning_fixture as _fx

    class _StrictD27(CustodyTransferRule):
        def preconditions(self, proposal, world):
            return super().preconditions(proposal, world) + (
                ConditionResult("strict_extra_guard", Status.FALSE, detail="严格额外护栏拒绝"),)

    class _TagAD27(CustodyTransferRule):
        def effects(self, proposal, world):
            return (SimpleNamespace(axis="custodian", subject="lamp", value="tag-A"),)

    class _TagBD27(CustodyTransferRule):
        def effects(self, proposal, world):
            return (SimpleNamespace(axis="custodian", subject="lamp", value="tag-B"),)

    def _prop(eid):
        return EventProposal(event_id=eid, event_type="custody_transfer", actor="b",
                             participants=(("receiver", "a"),), objects=("lamp",),
                             at=1, location="office", origin="test")

    mgr, br, _ = _fx.make_lamp_world(history_id="d27-world")
    rt = br.runtime
    normal, strict = CustodyTransferRule(), _StrictD27()
    dep_n = _replace(RuleDependency.from_event_rule(normal), complete=True)
    dep_s = _replace(RuleDependency.from_event_rule(strict), complete=True)

    def verdicts(ctx, r, dep):
        q = ctx.evaluate_event(r, _prop("d27-ev"), dependency=dep)
        return (q.value_state, [rec.outcome["verdict"] for rec in q.records])

    # 独立正对照：干净上下文各自给出预期结论（与 A02 同场景）
    fresh_n = verdicts(AnalysisContext("d27-f1", runtime=rt), normal, dep_n)
    fresh_s = verdicts(AnalysisContext("d27-f2", runtime=rt), strict, dep_s)
    assert fresh_n[1] == ["valid"] and fresh_s[1] == ["rejected"], (fresh_n, fresh_s)

    # 反例 1：同一上下文混查两个同身份不同实现，结果必须与先后顺序无关
    ctx1 = AnalysisContext("d27-a", runtime=rt)
    n1 = verdicts(ctx1, normal, dep_n)
    s1 = verdicts(ctx1, strict, dep_s)
    n2 = verdicts(ctx1, normal, dep_n)
    s2 = verdicts(ctx1, strict, dep_s)
    assert s1 == fresh_s and n1 == fresh_n and n2 == fresh_n and s2 == fresh_s, \
        f"字段 d27_order_invariant 查询顺序污染了规则结论：n1={n1} s1={s1} n2={n2} s2={s2}"

    ctx2 = AnalysisContext("d27-b", runtime=rt)
    s_first = verdicts(ctx2, strict, dep_s)
    n_after = verdicts(ctx2, normal, dep_n)
    assert s_first == fresh_s and n_after == fresh_n, (s_first, n_after)

    # 反例 2：两个都 valid 但 effects 不同的实现交替查询，validate 与 effects 均对应各自实现
    ta, tb = _TagAD27(), _TagBD27()
    dep_t = _replace(RuleDependency.from_event_rule(ta), complete=True)
    ctx3 = AnalysisContext("d27-eff", runtime=rt)
    out_a1 = ctx3.evaluate_event(ta, _prop("d27-e1"), dependency=dep_t)
    out_b = ctx3.evaluate_event(tb, _prop("d27-e2"), dependency=dep_t)
    out_a2 = ctx3.evaluate_event(ta, _prop("d27-e3"), dependency=dep_t)
    eff_a1 = tuple(tuple(e) for rec in out_a1.records for e in rec.outcome["effects"])
    eff_b = tuple(tuple(e) for rec in out_b.records for e in rec.outcome["effects"])
    eff_a2 = tuple(tuple(e) for rec in out_a2.records for e in rec.outcome["effects"])
    assert out_a1.records and eff_a1 == (("custodian", "lamp", "tag-A"),), (out_a1.records, eff_a1)
    assert eff_b == (("custodian", "lamp", "tag-B"),), f"字段 d27_effects_cross_impl B 错用了引擎/效果：{eff_b}"
    assert eff_a2 == eff_a1 and eff_a1, (eff_a2, eff_a1)


CHECKS = [
    ("D01 属性地址稳定与阶段来源区分", check_d01),
    ("D02 属性身份与变量值及历史身份区分", check_d02),
    ("D03 六类值域结构", check_d03),
    ("D04 开放域不等于封闭枚举", check_d04),
    ("D05 基础等式约束", check_d05),
    ("D06 合法组合约束", check_d06),
    ("D07 互斥约束", check_d07),
    ("D08 间接依赖闭包", check_d08),
    ("D09 依赖循环检测", check_d09),
    ("D10 跨时间反馈不误判循环", check_d10),
    ("D11 未决与硬值分离", check_d11),
    ("D12 明确否定与 Both 不被候选覆盖", check_d12),
    ("D13 开放值域不伪造完整枚举", check_d13),
    ("D14 联合约束与预算不可满足区分", check_d14),
    ("D15 假设与分支隔离及硬证据保护", check_d15),
    ("D16 不完整规则依赖保守未验证", check_d16),
    ("D17 间接依赖闭包纳入联合展开", check_d17),
    ("D18 规则或约束变化后旧结果过期", check_d18),
    ("D19 查询不改时钟账本覆盖层与假设", check_d19),
    ("实验 A 铜灯交接四相关组合", check_experiment_a),
    ("实验 B 观察依赖改变相关变量", check_experiment_b),
    ("实验 C 两村缺粮联合约束", check_experiment_c),
    ("实验 D 候选历史隔离", check_experiment_d),
    ("实验 E 提前与延迟目标结果等价", check_experiment_e),
    ("D20 Unknown 不被当作 False", check_d20),
    ("D21 存在性与物品位置依赖", check_d21),
    ("D22 同刻依赖循环保守处理", check_d22),
    ("D23 规则版本与历史变化后结果失效", check_d23),
    ("D24 展开依据审计记录", check_d24),
    ("D25 硬值变量的完整世界计数", check_d25),
    ("实验 F 真实计算预算与零预算零求值", check_experiment_f),
    ("实验 G Both 排列不变性与硬证据守卫", check_experiment_g),
    ("实验 H PR05 历史推进与运行时版本失效", check_experiment_h),
    ("实验 I 假设范围与非平凡约束覆盖", check_experiment_i),
    ("实验 J 来源阶段与规则身份和自循环", check_experiment_j),
    ("实验 K PR03 权威验证与四值优先级一致", check_experiment_k),
    ("D26 统一证据合并层驱动事件观察与匹配", check_d26),
    ("实验 L 存在性继承 EffectiveWorld 四值", check_experiment_l),
    ("实验 M 假设与值域时间适用范围及跨版本拒绝", check_experiment_m),
    ("实验 N 空值域与全否定候选完整世界数归零", check_experiment_n),
    ("实验 O 观察者位置 Unknown 与 Both 独立保留", check_experiment_o),
    ("实验 P 多来源严格隔离与禁止排序回退", check_experiment_p),
    ("实验 Q 实际事件求值计数独立核对", check_experiment_q),
    ("实验 R 条件记录深层不可变", check_experiment_r),
    ("P14 无关受约束变量候选排列不变性", check_p14),
    ("P15 空值域联合展开与完整基线一致", check_p15),
    ("P16 非位置观察与 PR04 执行差分", check_p16),
    ("P17 存在性 True False Unknown 对称合并", check_p17),
    ("D27 同身份不同实现规则缓存隔离与 validate/effects 同源一致", check_d27_rule_impl_engine_isolation_and_canonical_effects),
]


def _case_id_of_name(name: str) -> str:
    import re as _re
    m = _re.match(r"^(D\d+|实验 [A-Z])(?:\s|$)", name)
    return m.group(1) if m else name


def main() -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled 检测到 Python 断言被关闭（sys.flags.optimize={sys.flags.optimize}），拒绝运行测试")
        return 1
    only = os.environ.get("DEPENDENCY_FILTER")
    exact_id = os.environ.get("DEPENDENCY_CASE_ID")
    active_filters = [k for k, v in (("DEPENDENCY_FILTER", only), ("DEPENDENCY_CASE_ID", exact_id)) if v]
    if os.environ.get("GITHUB_ACTIONS") == "true" and active_filters:
        print(f"字段 ci_filter_forbidden CI 环境禁止筛选变量缩小回归：{active_filters}")
        return 1
    if only and exact_id:
        print("字段 ambiguous_filter 不能同时设置 DEPENDENCY_FILTER 与 DEPENDENCY_CASE_ID")
        return 1
    if exact_id:
        selected = [item for item in CHECKS if _case_id_of_name(item[0]) == exact_id or item[0] == exact_id]
        if not selected:
            print(f"字段 case_zero_match DEPENDENCY_CASE_ID={exact_id!r} 零匹配：未命中任何用例")
            return 1
        if len(selected) > 1:
            print(f"字段 case_ambiguous DEPENDENCY_CASE_ID={exact_id!r} 命中多项用例：{[n for n, _ in selected]}")
            return 1
        print(f"定向实际命中用例: {[n for n, _ in selected]}")
    elif only:
        selected = [item for item in CHECKS if only in item[0]]
        if not selected:
            print(f"字段 filter_zero_match DEPENDENCY_FILTER={only!r} 零匹配：未命中任何用例")
            return 1
    else:
        selected = CHECKS
    failed = 0
    for name, fn in selected:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {name}: {type(e).__name__}: {e}")
            failed += 1
        else:
            print(f"PASS {name}")
    total = len(selected)
    print(f"\n{total} 项检查 | {failed} 项失败" if failed else f"\n{total} 项检查 | 全部通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
