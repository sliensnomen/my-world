#!/usr/bin/env python3
"""PR06 因果依赖与延迟实例化独立测试（不引 pytest）。"""
from __future__ import annotations

import itertools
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
from simulation.execution import EventProposal, EffectiveValue  # noqa: E402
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
    conditions = (*rule.check_inputs(prop), *rule.preconditions(prop, world))
    values = [c.status for c in conditions]
    if Status.FALSE in values:
        legal, verdict = False, "Rejected"
    elif Status.BOTH in values:
        legal, verdict = None, "Conflict"
    elif Status.UNKNOWN in values:
        legal, verdict = None, "Unresolved"
    else:
        legal, verdict = True, "Valid"
    effects = [list(item) for item in ((e.axis, e.subject, e.value) for e in rule.effects(prop, world))] if legal is True else []
    observations = {}
    if visibility is not None:
        vis = visibility_rule()
        allowed = vis.candidate_receivers(prop)
        for observer in visibility:
            observer_loc = world.effective("location", observer).value if observer in allowed else None
            observations[observer] = bool(legal is True and observer in allowed and vis.allows_receiver(prop, observer_loc))
    return {
        "legal": legal, "verdict": verdict,
        "conditions": {f"{i}:{c.name}": c.status.value for i, c in enumerate(conditions)},
        "exclusions": [f"{i}:{c.name}" for i, c in enumerate(conditions) if c.status is not Status.TRUE],
        "effects": effects, "observations": observations,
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
        actual = dict(matches[0].outcome)
        assert actual == expected, f"字段 experiment_A.outcome 条件记录与完整世界不同：{actual} != {expected}"
    assert result.dedup_baseline <= 16 and isinstance(result.dedup_baseline, int), "字段 dedup_baseline 缺失"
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
        assert len(matches) == 1 and dict(matches[0].outcome) == expected, \
            "字段 experiment_B.outcome 观察结果与完整世界不一致"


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
    ctx.add_constraint(AllowedCombinations((
        {CUST: "li", WL: "dock"}, {CUST: "zhang", WL: "warehouse"},
        {CUST: "li", WL: "warehouse"}, {CUST: "zhang", WL: "dock"},
    )))
    rule = CustodyTransferRule()
    lazy = ctx.evaluate_event(rule, proposal(), dependency=custody_dep())
    observed = ctx.evaluate_observation(visibility_rule(), rule, proposal(), ("zhao",))
    full_worlds = all_four_combos()
    for result, visibility in ((lazy, None), (observed, ("zhao",))):
        assert result.coverage_complete and result.unresolved_combinations == 0, "字段 experiment_E.coverage 未完整覆盖声明范围"
        for full in full_worlds:
            expected = reference_eval(rule, proposal(), full, visibility=visibility)
            matches = [r for r in result.records if all(full.get(k) == v for k, v in r.fixed.items())]
            assert len(matches) == 1, "字段 experiment_E.coverage 合法世界遗漏或非法世界重复"
            actual = dict(matches[0].outcome)
            assert actual == expected, f"字段 experiment_E.equivalence 目标字段不一致：{actual} != {expected}"


def check_d20():
    ctx = AnalysisContext("unknown", runtime=micro_runtime())
    ctx.add_variable(CUST, Domain.single("li"), base_value="li")
    result = ctx.evaluate_event(CustodyTransferRule(), proposal(), dependency=custody_dep())
    assert result.condition_records == 1 and result.records[0].outcome["legal"] is None and \
        result.records[0].outcome["verdict"] == "Unresolved", \
        "字段 unknown 未决证据被当作 False 拒绝"


def check_d21():
    ctx = AnalysisContext("existence", runtime=micro_runtime(), rule_dependencies=[custody_dep()])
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
]


def main():
    failed = 0
    only = os.environ.get("DEPENDENCY_FILTER")
    selected = [item for item in CHECKS if only in item[0]] if only else CHECKS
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
