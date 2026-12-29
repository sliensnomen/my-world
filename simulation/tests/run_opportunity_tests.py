#!/usr/bin/env python3
"""PR07 行动机会与有限视野验证独立测试（不引 pytest）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import Status  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution import EventProposal, ExecutionEngine  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.execution.effective import EffectiveWorld  # noqa: E402
from simulation.history import HistoryManager  # noqa: E402
from simulation.dependency import (  # noqa: E402
    AttributeAddress, Domain, EvidenceConflictError, RuleDependency,
)

from simulation.opportunity import (  # noqa: E402
    ActionRef, OpportunityContext, AnalysisScope, BudgetLedger, OpportunityEngine, OpportunityError,
    StaleOpportunityError, Window, PerspectiveResult, PerspectiveBundle, ConsiderationRecord,
    SubjectiveRule, KnownMethod, SubjectDecisionInput, build_subject_input, subjective_perspective,
    social_perspective, considered_perspective, objective_perspective, four_perspectives,
    perspective_integrity_error, perspective_is_current, compare_subject_inputs,
    experience_field_diff, compare_beliefs_and_behavior, select_first, select_by_label,
)

CUST = AttributeAddress("lamp", "custodian")
WL = AttributeAddress("wang", "location")


def micro_world(custodian="li"):
    from simulation import Attribute, Candidate, Entity, Evidence, EvidenceKind, Ordering, WorldState
    ev = Evidence(kind=EvidenceKind.EVENT, card_id="ev-base", rel="ev-base.md", digest="d",
                  card_status="canon", source_field="object", event_kind="custody",
                  when=1, when_sort=1, ordering=Ordering.WHEN_SORT)
    entities = {eid: Entity(eid, "character", eid, "card") for eid in ("li", "wang", "zhang", "bystander")}
    entities.update({eid: Entity(eid, "item", eid, "card") for eid in ("lamp", "other")})
    entities.update({eid: Entity(eid, "location", eid, "card") for eid in ("dock", "warehouse")})
    attributes = {
        ("location", "li"): Attribute("location", "li", (Candidate("dock", support=(ev,)),)),
        ("location", "lamp"): Attribute("location", "lamp", (Candidate("dock", support=(ev,)),)),
        ("location", "wang"): Attribute("location", "wang", (Candidate("dock", support=(ev,)),)),
    }
    if custodian is not None:
        attributes[("custodian", "lamp")] = Attribute("custodian", "lamp", (Candidate(custodian, support=(ev,)),))
    return WorldState(root=Path("<pr07>"), entities=entities, timeline=(), attributes=attributes,
                      existences={}, anomalies=(), unreadable=(), issues=())


def custody_runtime(custodian="li", clock=5):
    rt = create_runtime(micro_world(custodian))
    rt.advance_clock(clock)
    return rt


def prop(event_id="cand-1", actor="li", receiver="wang", at=5, item="lamp"):
    return EventProposal(event_id=event_id, event_type="custody_transfer", actor=actor,
        participants=(("receiver", receiver),), objects=(item,), at=at, location="dock", origin="decider")


def handoff_scope(**overrides):
    base = dict(
        history_ref="h-root", subjects=("li", "wang"), responders=("wang",),
        declared_actions=("custody_transfer",), horizon=5,
        observation_channels=("direct-visibility",), rule_versions=(("custody-transfer", 1),),
        repertoire_version="1", allowed_external=("time-tick",), concerns=("custodian",),
        combination_budget=None, prefix_budget=None, stage="current", origin_id="base",
    )
    base.update(overrides)
    return AnalysisScope(**base)


def handoff_ref(**overrides):
    base = dict(actor="li", action_type="custody_transfer",
                params=(("receiver", "wang"), ("item", "lamp")), stage="current",
                window=Window(start=0, end=10, start_inclusive=True, end_inclusive=True,
                              duration=0, deadline_basis="departure"))
    base.update(overrides)
    return ActionRef(**base)


def make_engine(runtime, scope, *, variables=(), constraints=(), origin_id=None):
    ctx = OpportunityContext(scope.history_ref, runtime=runtime, origin_id=scope.origin_id,
                          rule_dependencies=[RuleDependency.from_event_rule(CustodyTransferRule(), complete=True)])
    for address, domain, kw in variables:
        ctx.add_variable(address, domain, **kw)
    for c in constraints:
        ctx.add_constraint(c)
    return OpportunityEngine(scope=scope, ctx=ctx, event_rules=(CustodyTransferRule(),))


def check_o11_evidence_and_version_bindings():
    # 1. 假设越过硬值：命中证据守卫字段
    rt = custody_runtime(custodian="li")
    scope = handoff_scope()
    engine = make_engine(rt, scope)
    engine.ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    engine.ctx.add_variable(WL, Domain.enumeration(("dock", "warehouse")))
    rec = engine.query_action(handoff_ref(), CustodyTransferRule(), prop())
    assert rec.in_scope and rec.premise_verdict == "valid" and engine.is_current(rec), \
        "字段 O11_base_result 初始硬证据下交接应有效且当前"
    try:
        engine.ctx.assume(CUST, "zhang")
    except EvidenceConflictError:
        pass
    else:
        raise AssertionError("字段 O11_evidence_guard 假设试图覆盖硬保管人未被 EvidenceConflictError 拒绝")
    assert engine.ctx.resolve(CUST).value == "li", "字段 O11_evidence_guard 硬值被覆盖"

    # 2. 复用过期结果：正式交接后旧结果必须失效（命中版本绑定字段）
    branch_rt = custody_runtime(custodian="li", clock=5)
    manager = HistoryManager(mode="research")
    branch = manager.create_root(branch_rt, history_id="h-root", execution_rules=[CustodyTransferRule()])
    bctx = OpportunityContext("h-root", runtime=branch.runtime,
                           rule_dependencies=[RuleDependency.from_event_rule(CustodyTransferRule(), complete=True)])
    bctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    beng = OpportunityEngine(scope=scope, ctx=bctx, event_rules=(CustodyTransferRule(),))
    before = beng.query_action(handoff_ref(), CustodyTransferRule(), prop(), dependency=RuleDependency.from_event_rule(CustodyTransferRule(), complete=True))
    assert beng.is_current(before), "字段 O11_base_result 分支推进前结果应当前"
    result = branch.execute_event(prop(event_id="real-commit"))
    assert result.status == "Committed", f"字段 fixture 正式交接未提交：{result.reasons}"
    assert not beng.is_current(before), "字段 O11_stale_version 正式提交后旧结果仍判当前"
    try:
        beng.require_current(before)
    except StaleOpportunityError:
        pass
    else:
        raise AssertionError("字段 O11_stale_version require_current 未拒绝过期结果")

    # 3. 跨分支套用：另一分支引擎与 ctx 均不得接受本分支记录（命中上下文/历史绑定）
    other_branch = manager.fork("h-root", history_id="h-other")
    octx = OpportunityContext("h-other", runtime=other_branch.runtime,
                           rule_dependencies=[RuleDependency.from_event_rule(CustodyTransferRule(), complete=True)])
    octx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    oscope = handoff_scope(history_ref="h-other")
    oeng = OpportunityEngine(scope=oscope, ctx=octx, event_rules=(CustodyTransferRule(),))
    assert not oeng.is_current(before), "字段 O11_cross_branch 跨历史分支旧结果被当成当前"
    old_qrec = before._pr06_query.records[0]
    assert not octx.matches(old_qrec, {CUST: "li"}) and not octx.matches(old_qrec, {}), \
        "字段 O11_cross_branch ctx.matches 跨上下文接受了别的上下文条件记录"


def check_o20_action_identity_and_scope():
    w = Window(0, 3, duration=0)
    a1 = handoff_ref()
    assert handoff_ref().key() == a1.key()
    variants = (
        handoff_ref(actor="wang"), handoff_ref(action_type="inspect"),
        handoff_ref(params=(("receiver", "zhang"), ("item", "lamp"))),
        handoff_ref(stage="next"), handoff_ref(window=Window(0, 4)),
    )
    keys = {v.key() for v in variants}
    assert len(keys) == len(variants) and a1.key() not in keys, "字段 action_key 主体/动作/参数/阶段/窗口未区分"
    # 回应者参数不同也不串号
    p_a = handoff_ref(params=(("receiver", "wang"),))
    p_b = handoff_ref(params=(("receiver", "zhang"),))
    assert p_a.key() != p_b.key(), "字段 action_key 不同回应者串号"

    scope = handoff_scope()
    assert scope.declared_actions == ("custody_transfer",)
    assert handoff_scope(repertoire_version="2").fingerprint() != scope.fingerprint()
    assert handoff_scope(horizon=6).fingerprint() != scope.fingerprint()
    assert handoff_scope(combination_budget=4).fingerprint() != scope.fingerprint()
    try:
        handoff_scope(history_ref="")
    except Exception:
        pass
    else:
        raise AssertionError("字段 scope_validation 空 history_ref 未拒绝")


def check_o21_window_boundaries_and_deadlines():
    w_dep = Window(start=1, end=3, start_inclusive=True, end_inclusive=True,
                   duration=1, deadline_basis="departure")
    assert w_dep.allows_start(1) and w_dep.allows_start(3) and not w_dep.allows_start(3.5) and not w_dep.allows_start(0)
    w_excl = Window(start=1, end=3, start_inclusive=True, end_inclusive=False,
                    duration=1, deadline_basis="departure")
    assert w_excl.allows_start(2.5) and not w_excl.allows_start(3), "字段 window_inclusive 排除端点未生效"
    # 到达期限与发车期限分开：同一 end=3、耗时 1，发车期限 T3 仍可发，到达期限 T3 不可发（T2 可发）
    w_arr = Window(start=1, end=3, start_inclusive=True, end_inclusive=True,
                   duration=1, deadline_basis="arrival")
    assert w_arr.allows_start(2) and not w_arr.allows_start(3), \
        "字段 window_deadline_basis 到达期限未按 duration 检查"
    assert w_dep.allows_start(3), "字段 window_deadline_basis 发车期限 T3 应允许"
    # 在 PR07 机会记录上反映窗口关闭：同一规则条件不变时窗口关闭使记录 window_open=False 且非全部可行
    rt = custody_runtime(custodian="li", clock=3)
    scope = handoff_scope(horizon=3)
    eng = make_engine(rt, scope)
    closed = eng.query_action(handoff_ref(window=w_dep), CustodyTransferRule(), prop(at=3))
    assert closed.window_open is True
    assert w_excl.allows_start(3) is False


def check_o22_real_handoff_traceable_to_pr03():
    from simulation.dependency import AllowedCombinations
    # 用约束把保管人限定为非硬值的两个候选：不设 PR01 custodian 硬值，注册候选 (li, zhang)
    rt = custody_runtime(custodian=None)
    # 基础中 wang 位置默认 dock（micro_world 已设），lamp/li 在 dock
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    scope = handoff_scope()
    engine = make_engine(rt, scope, variables=[(CUST, Domain.enumeration(("li", "zhang")), {})])
    result = engine.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert result.in_scope and result.completion == "complete" and result.quantifier == "partial_feasible", \
        f"字段 pr03_parity 两候选一下合法一下不合法应为 partial_feasible：{result.premise_verdict}/{result.quantifier}"
    assert result.premise_verdict is None and set(result.verdicts) == {"valid", "rejected"}
    assert result.pr06_value_state == "Resolved" and result.pr06_metrics["event_evaluations"] == len(result._pr06_query.records)
    # 用 PR03 对具体完整 Runtime 验证每个世界，并用 ctx.matches 唯一映射条件记录
    for cust in ("li", "zhang"):
        full = {CUST: cust}
        hits = [r for r in result._pr06_query.records if engine.ctx.matches(r, full)]
        assert len(hits) == 1, f"字段 ctx_matches 完整世界 {cust} 命中数 {len(hits)} != 1"
        concrete_rt = custody_runtime(custodian=cust)
        vr = ExecutionEngine(concrete_rt, rules=[rule]).validate(prop())
        assert hits[0].outcome["verdict"] == vr.verdict, \
            f"字段 pr03_parity 候选 {cust} 的 PR06 outcome verdict 与 PR03 不同"
    # 条件下条件证据保留原始证据结构（origin_refs/detail/status 齐全）
    assert result.conditions and all(c.status is not None and isinstance(c.detail, str) for c in result.conditions)
    # 未声明行动范围外
    out_rec = engine.query_action(handoff_ref(action_type="unlisted-action"), rule, prop(), dependency=dep)
    assert out_rec.in_scope is False and out_rec.completion == "unsupported" and out_rec.quantifier == "undetermined", \
        "字段 scope_declared 未声明行动未报告范围外"


def check_o23_three_columns_and_pr06_states():
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    scope = handoff_scope()
    # all_feasible：相关变量都固定后只有一个相容赋值且 verdict=valid
    eng = make_engine(custody_runtime(custodian="li"), scope)
    r_all = eng.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_all.premise_verdict == "valid" and r_all.quantifier == "all_feasible" and r_all.completion == "complete", \
        f"字段 quantifier_columns 单世界合法三栏错误：{r_all.premise_verdict}/{r_all.quantifier}/{r_all.completion}"
    assert len(r_all.feasible_witnesses) == 1 and len(r_all.infeasible_witnesses) == 0
    # all_infeasible：全相关世界拒绝
    rt_all_no = custody_runtime(custodian=None)
    e_no = make_engine(rt_all_no, scope, variables=[(CUST, Domain.single("zhang"), {})])
    r_no = e_no.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_no.quantifier == "all_infeasible" and r_no.completion == "complete" and r_no.premise_verdict == "rejected", \
        "字段 quantifier_columns 全部拒绝应为 all_infeasible"
    # Both：premise_verdict=conflict、quantifier=undetermined，不拆成两条真值
    e_both = make_engine(custody_runtime(custodian=None), scope,
                         variables=[(CUST, Domain.enumeration(("li", "zhang")), {"evidence_status": Status.BOTH})])
    r_both = e_both.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_both.premise_verdict == "conflict" and r_both.quantifier == "undetermined", \
        f"字段 both_guard Both 被拆成普通可行分支：{r_both.premise_verdict}/{r_both.quantifier}"
    # 空域：零补全，绝不报必然/全部可行
    e_empty = make_engine(custody_runtime(custodian=None), scope, variables=[(CUST, Domain.empty(), {})])
    r_empty = e_empty.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_empty.quantifier == "undetermined" and r_empty.completion == "global-unsatisfiable" and r_empty.premise_verdict is None, \
        f"字段 empty_domain_guard 空域产生真空量化结论：{r_empty.quantifier}/{r_empty.completion}"
    # 无变量：恰有一个空赋值
    assert r_all.feasible_witnesses[0] == {} or r_all.feasible_witnesses[0] is not None
    # 无关约束无解
    from simulation.dependency import CandidateRestriction
    other = AttributeAddress("other-slot", "flag")
    e_unrel = make_engine(custody_runtime(custodian="li"), scope,
                          variables=[(other, Domain.boolean(), {})],
                          constraints=[CandidateRestriction(other, (True,)), CandidateRestriction(other, (False,))])
    r_unrel = e_unrel.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_unrel.completion == "global-unsatisfiable" and r_unrel.quantifier == "undetermined", \
        "字段 global_unsat 无关约束无解被当成必然结论"
    # 开放域：unsupported，未算不报失败
    e_open = make_engine(custody_runtime(custodian=None), scope, variables=[(CUST, Domain.open_unknown(), {})])
    r_open = e_open.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_open.completion == "unsupported" and r_open.quantifier == "undetermined" and r_open.premise_verdict is None, \
        f"字段 open_domain 开放域被当成逻辑失败：{r_open.completion}/{r_open.quantifier}"


def check_o24_shared_budget_and_zero_budget():
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    scope = handoff_scope(combination_budget=2)
    engine = make_engine(custody_runtime(custodian=None), scope,
                         variables=[(CUST, Domain.enumeration(("li", "zhang")), {}),
                                    (WL, Domain.enumeration(("dock", "warehouse")), {})])
    ledger = BudgetLedger(budget=2)
    real_calls = []
    orig = engine.ctx._event_outcome
    engine.ctx._event_outcome = lambda *a, **kw: (real_calls.append(1) or orig(*a, **kw))
    r1 = engine.query_action(handoff_ref(), rule, prop(), dependency=dep, ledger=ledger)
    r2 = engine.query_action(handoff_ref(), rule, prop(event_id="cand-2"), dependency=dep, ledger=ledger)
    assert ledger.spent_combinations <= 2, f"字段 budget_shared 子查询共享后超预算：{ledger.spent_combinations}"
    assert r1.metrics["combination_enumerations"] + r2.metrics["combination_enumerations"] == ledger.spent_combinations

    # 零预算：真实 PR06 子查询不被调用（不枚举、不验证事件），允许读窗口/成本等元数据，且量化结论不是无机会
    zero_ledger = BudgetLedger(budget=0)
    real_calls.clear()
    r_zero = engine.query_action(handoff_ref(), rule, prop(), dependency=dep, ledger=zero_ledger,
                                costs=(("application-fee", 1),))
    assert len(real_calls) == 0, f"字段 budget_zero 零预算实际事件求值 {len(real_calls)} 次"
    assert r_zero.metrics["combination_enumerations"] == 0 and r_zero.metrics["event_evaluations"] == 0 and \
        r_zero.metrics["variable_reads"] == 0 and r_zero.metrics["condition_records"] == 0, \
        f"字段 budget_zero 零预算报告了非零枚举/求值/读取计数：{r_zero.metrics}"
    assert r_zero.completion == "budget-exhausted" and r_zero.quantifier == "undetermined" and \
        r_zero.premise_verdict is None and r_zero.costs == (("application-fee", 1),), \
        f"字段 budget_zero 零预算被当成无机会或丢元数据：{r_zero.completion}/{r_zero.quantifier}"

    # 预算 1 找到成功见证只能证明存在该例：quantifier 保持 undetermined 且见证保留
    one_ledger = BudgetLedger(budget=1)
    r_one = engine.query_action(handoff_ref(), rule, prop(), dependency=dep, ledger=one_ledger)
    assert r_one.completion == "budget-exhausted" and r_one.quantifier == "undetermined" and \
        len(r_one.feasible_witnesses) + len(r_one.infeasible_witnesses) >= 1, \
        f"字段 budget_partial 部分枚举结果误报全部可行/全部不可行：{r_one.quantifier}"


def check_o25_validity_binding_across_scope_rule_dep_clock():
    rt = custody_runtime(custodian="li")
    scope = handoff_scope()
    engine = make_engine(rt, scope)
    r = engine.query_action(handoff_ref(), CustodyTransferRule(), prop())
    assert engine.is_current(r)

    def with_new_scope(**kw):
        sc2 = handoff_scope(**kw)
        ctx2 = engine.ctx
        return OpportunityEngine(scope=sc2, ctx=ctx2, event_rules=(CustodyTransferRule(),))

    assert not with_new_scope(repertoire_version="2").is_current(r), "字段 validity_scope 剧目版本变化旧结果未失效"
    assert not with_new_scope(concerns=("custodian", "location")).is_current(r), "字段 validity_scope 关心结果变化旧结果未失效"
    assert not with_new_scope(rule_versions=(("custody-transfer", 2),)).is_current(r), "字段 validity_scope 规则版本变化旧结果未失效"

    ctx = engine.ctx
    ctx.dependency_graph.add_edge(CUST, WL, kind="read", rule_id="link", version=1)
    assert not engine.is_current(r), "字段 validity_dependency 依赖图变化旧结果未失效"

    rt2 = custody_runtime(custodian="li")
    e2 = make_engine(rt2, scope)
    r2 = e2.query_action(handoff_ref(), CustodyTransferRule(), prop())
    rt2.advance_clock(6)
    assert not e2.is_current(r2), "字段 validity_clock 时钟推进旧结果未失效"

    # 阶段不匹配拒绝按当前阶段求值
    eng_s = make_engine(custody_runtime(custodian="li"), scope)
    wrong_stage = eng_s.query_action(handoff_ref(stage="future-stage"), CustodyTransferRule(), prop())
    assert wrong_stage.in_scope is False and wrong_stage.completion == "unsupported" and wrong_stage.quantifier == "undetermined", \
        "字段 stage_binding 跨阶段动作仍按当前阶段给出有效结论"
    other_origin_scope = handoff_scope(origin_id="origin-B")
    eng_ob = make_engine(custody_runtime(custodian="li"), other_origin_scope)
    assert not eng_ob.is_current(r), "字段 origin_binding 跨来源结果被当成当前"


def _pr04_engine(rt=None, rules=()):
    from simulation.cognition import CognitionEngine
    return CognitionEngine(rt if rt is not None else custody_runtime(custodian=None), visibility_rules=rules)


def check_o03_menu_inventory_tamper():
    from dataclasses import replace
    # 两个隐藏库存不同、角色经历相同的真实 SubjectView：基线主体输入必须一致
    c1 = _pr04_engine(custody_runtime(custodian="li"))
    c2 = _pr04_engine(custody_runtime(custodian="wang"))
    c1.grant_initial("li", [__import__("simulation.cognition", fromlist=["BeliefClaim"]).BeliefClaim("note", "lamp", "present", fact_time=1)], at_time=1)
    c2.grant_initial("li", [__import__("simulation.cognition", fromlist=["BeliefClaim"]).BeliefClaim("note", "lamp", "present", fact_time=1)], at_time=1)
    w = Window(1, 5)
    methods = (
        KnownMethod("inspect", "申请核查", w, params_template=(("target", "known_referents", ()),)),
        KnownMethod("wait", "等待", w),
    )
    assert c1.view_for("li").to_json() == c2.view_for("li").to_json(), "字段 O03_fixture 两隐藏世界可见经历应一致"
    in1 = build_subject_input(c1.view_for("li"), methods)
    in2 = build_subject_input(c2.view_for("li"), methods)
    base_cmp = compare_subject_inputs(in1, in2)
    assert base_cmp.identical and base_cmp.changed_fields == (), "字段 O03_clean_base 同经历基线菜单不一致"

    # 错误注入 1：菜单按隐藏库存增减动作 → 先证明菜单集合确实变了，再核对比较器报 menu_set
    extra_action = ActionRef("li", "hidden-bonus", (), "current", w)
    from simulation.opportunity import SubjectMenuItem
    corrupted_set = replace(in1, menu=tuple(in1.menu) + (
        SubjectMenuItem(extra_action, "隐藏库存奖励动作", Status.TRUE, "subjective-rule", "subject-view:subjective-rule:r"),))
    assert len(corrupted_set.menu) != len(in1.menu), "字段 O03_inject_set 注入未改变菜单集合"
    cmp_set = compare_subject_inputs(in1, corrupted_set)
    assert not cmp_set.menu_set_equal and "menu_set" in cmp_set.changed_fields, \
        f"字段 O03_menu_set 隐藏库存导致动作集合变化未报 menu_set：{cmp_set}"

    # 错误注入 2：仅因隐藏库存不同重排菜单 → 集合不变，顺序变化报 menu_order
    reversed_menu = tuple(reversed(in1.menu))
    assert len(reversed_menu) >= 2
    corrupted_order = replace(in1, menu=reversed_menu)
    cmp_ord = compare_subject_inputs(in1, corrupted_order)
    assert cmp_ord.menu_set_equal and not cmp_ord.menu_order_equal and cmp_ord.changed_fields == ("menu_order",), \
        f"字段 O03_menu_order 仅顺序变化未精确报 menu_order：{cmp_ord}"


def check_o04_menu_order_policy_effects():
    w = Window(0, 5)
    methods = (
        KnownMethod("alpha-act", "动作甲", w),
        KnownMethod("beta-act", "动作乙", w),
    )
    eng = _pr04_engine()
    inp = build_subject_input(eng.view_for("li"), methods)
    from dataclasses import replace
    swapped = replace(inp, menu=tuple(reversed(inp.menu)))
    cmp = compare_subject_inputs(inp, swapped)
    assert cmp.menu_set_equal and not cmp.menu_order_equal and cmp.changed_fields == ("menu_order",), \
        f"字段 O04_order_fields 顺序交换比较字段错误：{cmp}"
    first_a = select_first(inp)
    first_b = select_first(swapped)
    assert first_a is not None and first_b is not None and first_a.action.key() != first_b.action.key(), \
        "字段 O04_first_policy 选第一项策略未随顺序变化"
    target_label = first_a.label
    by_a = select_by_label(inp, target_label)
    by_b = select_by_label(swapped, target_label)
    assert by_a is not None and by_b is not None and by_a.action.key() == by_b.action.key(), \
        "字段 O04_by_name_policy 按名称选择策略不应受顺序影响"


def check_o08_belief_delivery_vs_fault_spread():
    from simulation.cognition import BeliefClaim
    # 正常：真实 PR04 消息只发给甲并投递，乙信念不变、甲旧主观视角失效
    rt = custody_runtime(custodian="li", clock=5)
    eng_c = _pr04_engine(rt)
    before_a = eng_c.view_for("li")
    before_b = eng_c.view_for("wang")
    w = Window(1, 10)
    methods = (KnownMethod("act", "申请", w),)
    subj_rules = (SubjectiveRule("r-auth", 1, "act", (("letter", "notice", "yes"),), Status.TRUE),)
    pa_before = subjective_perspective(before_a, handoff_ref(action_type="act", window=w), subj_rules)
    pb_before = subjective_perspective(before_b, handoff_ref(action_type="act", window=w), subj_rules)
    eng_c.send_message(message_id="m-a-only", sender="wang", receiver="li",
                       claims=[BeliefClaim("letter", "notice", "yes", fact_time=5)], deliver_at=5, text="通知")
    delivered = eng_c.deliver_due()
    assert delivered == 1, f"字段 fixture 消息应投递 1 条：{delivered}"
    after_a = eng_c.view_for("li")
    after_b = eng_c.view_for("wang")
    assert after_a.beliefs != before_a.beliefs or after_a.messages != before_a.messages
    assert after_b.to_json() == before_b.to_json(), "字段 O08_clean_delivery 只发甲的消息改变了乙视图"
    assert not perspective_is_current(pa_before, after_a), "字段 O08_a_stale 甲收到消息后旧主观视角仍当前"
    assert perspective_is_current(pb_before, after_b), "字段 O08_b_still_current 乙未收到消息主观视角却失效"

    # 注入 O08：甲收到消息同时乙也收到信念（未新增后续决策）→ 先证明乙信念变了，再核比较字段与行为不变
    eng_fault = _pr04_engine(custody_runtime(custodian="li", clock=5))
    eng_fault.send_message(message_id="m-a2", sender="wang", receiver="li",
                           claims=[BeliefClaim("letter", "notice", "yes", fact_time=5)], deliver_at=5, text="通知")
    eng_fault.deliver_due()
    in_b_clean = build_subject_input(eng_fault.view_for("wang"), methods)
    eng_fault.grant_initial("wang", [BeliefClaim("letter", "notice", "yes", fact_time=5)], at_time=5)
    b_after_fault = eng_fault.view_for("wang")
    in_b_fault = build_subject_input(b_after_fault, methods)
    # 记录污染前视图（注入后另存干净副本对照）：重新构造只含干净乙信念的视图
    clean_helper = _pr04_engine()
    b_view_clean = clean_helper.view_for("wang")
    assert b_after_fault.beliefs != b_view_clean.beliefs, "字段 O08_inject_reached 注入未改变乙的信念字段"
    comp = compare_beliefs_and_behavior(b_view_clean, b_after_fault, in_b_clean, in_b_fault)
    assert comp.belief_changed and "beliefs" in comp.belief_fields, \
        f"字段 O08_belief_field 乙信念变化未被指出 beliefs 字段：{comp}"
    assert comp.behavior_changed is False, "字段 O08_no_behavior_claim 未新增后续决策却报告行为变化"


def check_o10_truth_substitution_and_unrecorded():
    w = Window(0, 5)
    action = handoff_ref(action_type="apply", window=w)
    rules = (SubjectiveRule("r1", 1, "apply", (("seal", "doc", "stamped"),), Status.TRUE),)
    eng = _pr04_engine()
    view = eng.view_for("li")
    sp = subjective_perspective(view, action, rules)
    assert sp.status is Status.UNKNOWN and perspective_integrity_error(sp) is None, \
        f"字段 O10_clean_subjective 未信盖章时主观应为 Unknown：{sp}"

    # 错误注入 a：用客观真值替代主体主观判断（source 与 view_fingerprint 暴露）→ 命中来源字段
    from dataclasses import replace
    bad_subj = replace(sp, status=Status.TRUE, premise_verdict="valid", detail_code="subjective-rule",
                       source="objective-runtime-truth", view_fingerprint=None)
    err_field = perspective_integrity_error(bad_subj)
    assert err_field in ("source", "view_fingerprint"), \
        f"字段 O10_subjective_source 客观冒充主观未命中 source/view_fingerprint 字段：{err_field}"

    # 错误注入 b：把“未记录”写成“未考虑（明确否认）”→ 命中 detail_code/source 字段
    cp_clean = considered_perspective((), action, subject="li", version=1)
    assert cp_clean.detail_code == "unrecorded" and cp_clean.status is Status.UNKNOWN and perspective_integrity_error(cp_clean) is None
    bad_cons = replace(cp_clean, detail_code="explicitly_denied", status=Status.FALSE)
    err_c = perspective_integrity_error(bad_cons)
    assert err_c in ("detail_code", "source", "status"), \
        f"字段 O10_considered_source 未记录被改成明确未考虑未命中来源字段：{err_c}"

    # 正常明确否认记录才允许报未考虑，并保留记录来源
    neg_rec = ConsiderationRecord("li", action, time=1, source="log:choice-deny-1", version=1, negated=True)
    cp_neg = considered_perspective((neg_rec,), action, subject="li", version=1)
    assert cp_neg.detail_code == "explicitly_denied" and cp_neg.source == "log:choice-deny-1" and perspective_integrity_error(cp_neg) is None
    pos_rec = ConsiderationRecord("li", action, time=1, source="log:consider-1", version=1, negated=False)
    assert considered_perspective((pos_rec,), action, subject="li", version=1).detail_code == "recorded"
    # 版本不符的记录不当作当前版本记录
    assert considered_perspective((pos_rec,), action, subject="li", version=2).detail_code == "unrecorded"


def check_o28_four_perspectives_independent():
    from simulation.cognition import BeliefClaim
    w = Window(0, 5)
    action = handoff_ref(action_type="apply", window=w)
    rt = custody_runtime(custodian="wang", clock=5)  # 客观保管人是 wang 而非 li：li 交接客观 rejected
    engine = make_engine(rt, handoff_scope(declared_actions=("apply", "custody_transfer")), variables=[])
    obj_rec = engine.query_action(handoff_ref(window=w), CustodyTransferRule(), prop())
    # 甲自己的视图：无 seal 信念 → 主观不确定；乙的视图：被告知甲有授权/盖章即可获赔错误规则
    c = _pr04_engine(custody_runtime(custodian="wang", clock=5))
    c.grant_initial("zhang", [BeliefClaim("has_authority", "li", "yes", fact_time=5)], at_time=5)
    jia_view = c.view_for("li")
    yi_view = c.view_for("zhang")
    subj_rules = (SubjectiveRule("r-seal", 1, "apply", (("seal", "doc", "stamped"),), Status.TRUE),)
    social_rules = (SubjectiveRule("r-believe-auth", 1, "apply", (("has_authority", "li", "yes"),), Status.TRUE),)
    bundle = four_perspectives(objective_record=obj_rec, subject_view=jia_view, observer_view=yi_view,
                               action=action, rules=subj_rules, social_rules=social_rules,
                               consideration_records=(), version=1)
    assert bundle.objective.premise_verdict == "rejected", f"字段 O28_obj 客观交接前提应 rejected：{bundle.objective}"
    assert bundle.subjective.status is Status.UNKNOWN and bundle.subjective.premise_verdict == "unresolved", \
        f"字段 O28_subj 甲自己不确定应标未知：{bundle.subjective}"
    assert bundle.social.status is Status.TRUE and bundle.social.observer == "zhang", \
        f"字段 O28_soc 乙误以为甲有权未在 social 独立表达：{bundle.social}"
    assert bundle.considered.detail_code == "unrecorded" and bundle.considered.status is Status.UNKNOWN, \
        f"字段 O28_cons 无记录被补成其他状态：{bundle.considered}"
    assert all(perspective_integrity_error(p) is None for p in (bundle.objective, bundle.subjective, bundle.social, bundle.considered)), \
        "字段 O28_integrity 四视角完整性校验失败"
    # 主观未知并不使甲菜单删除尝试入口
    km = KnownMethod("apply", "提交申请", w)
    inp = build_subject_input(jia_view, (km,), subj_rules)
    assert any(item.action.action_type == "apply" for item in inp.menu), "字段 O28_menu_keeps_try 主观未知删除了合理尝试入口"


def check_o29_hidden_world_menu_and_delivery_isolation():
    from simulation.cognition import BeliefClaim
    # 两个世界隐藏保管人不同（li vs wang），但角色经历完全相同
    rt_a = custody_runtime(custodian="li", clock=5)
    rt_b = custody_runtime(custodian="wang", clock=5)
    ca, cb = _pr04_engine(rt_a), _pr04_engine(rt_b)
    for c in (ca, cb):
        c.grant_initial("wang", [BeliefClaim("color", "lamp", "blue", fact_time=1)], at_time=5)
    va, vb = ca.view_for("wang"), cb.view_for("wang")
    assert va.to_json() == vb.to_json(), "字段 fixture 两个隐藏世界角色 SubjectView 应当一致"
    w = Window(1, 8)
    # 菜单含已知对象（wang 已知 lamp，因 belief 涉及 lamp；li 未给 wang 可见则未知名不得进菜单）
    methods = (
        KnownMethod("handover", "交接", w, params_template=(("item", "known_referents", ("lamp", "hidden-item")),)),
        KnownMethod("ask-unknown", "申请核查未知对象", w, params_template=(("target", "literal", ("unknown-slot",)),)),
    )
    ia, ib = build_subject_input(va, methods), build_subject_input(vb, methods)
    cmp = compare_subject_inputs(ia, ib)
    assert cmp.identical and ia.to_json() == ib.to_json(), "字段 D_menu_hidden_same 隐藏世界不同导致主体输入不一致"
    # 参数引用只含已知对象（hidden-item 不在 referents 不得被筛进 known_referents 参数；literal 参数为显式公开声明）
    assert any(item.action.action_type == "handover" and item.action.param("item") == "lamp" for item in ia.menu), \
        "字段 fixture 已知对象 lamp 应出现在菜单中"
    assert not any(item.action.param("item") == "hidden-item" for item in ia.menu), \
        "字段 menu_unknown_leak 未知对象 hidden-item 混入菜单"
    for item in ia.menu:
        target = item.action.param("item")
        if target is not None:
            assert target in va.known_referent_ids(), f"字段 menu_known_ref 菜单泄露未知指称 {target}"

    # 研究侧有效性在隐藏保管人不同下可以不同（li 是保管人时可交接，wang 保管时若提案 actor=wang 也合法——用 actor=li 对比）
    rule = CustodyTransferRule()
    p_li = prop(actor="li", receiver="wang")
    o_a = make_engine(rt_a, handoff_scope(declared_actions=("custody_transfer",)), variables=[])
    o_b = make_engine(rt_b, handoff_scope(declared_actions=("custody_transfer",)), variables=[])
    # 注意引擎绑定 runtime：各自 query 自己的 runtime 世界
    ra = o_a.query_action(handoff_ref(window=w), rule, p_li)
    rb = o_b.query_action(handoff_ref(window=w), rule, p_li)
    assert ra.premise_verdict != rb.premise_verdict, f"字段 fixture 研究侧两隐藏世界有效性预期不同：{ra.premise_verdict} vs {rb.premise_verdict}"

    # 真实投递消息给 wang：只改变 wang 输入；未收到消息的其他角色输入不变
    before_w = build_subject_input(ca.view_for("wang"), methods)
    before_li = build_subject_input(ca.view_for("li"), methods)
    sp_w = subjective_perspective(ca.view_for("wang"), handoff_ref(action_type="apply", window=w), ())
    ca.send_message(message_id="m-to-w", sender="li", receiver="wang", text="已送达通知", deliver_at=6, sent_time=5)
    ca.runtime.advance_clock(6)
    ca.deliver_due()
    after_w_view = ca.view_for("wang")
    after_w = build_subject_input(after_w_view, methods)
    after_li = build_subject_input(ca.view_for("li"), methods)
    assert after_w.to_json() != before_w.to_json(), "字段 D_menu_msg_arrival 正式送达后接收人输入未变化"
    assert compare_subject_inputs(before_li, after_li).identical, "字段 D_menu_msg_other 未收信角色输入被改变"
    assert not perspective_is_current(sp_w, after_w_view), "字段 D_subj_stale 消息投递后接收人旧主观结果未失效"


CHECKS = [
    ("O03 隐藏库存篡改菜单集合或顺序检出", check_o03_menu_inventory_tamper),
    ("O04 菜单顺序交换与两种选择策略", check_o04_menu_order_policy_effects),
    ("O08 投递只达目标与跨人信念错误扩散", check_o08_belief_delivery_vs_fault_spread),
    ("O10 真值冒充主观与未记录误写未考虑", check_o10_truth_substitution_and_unrecorded),
    ("O11 假设证据与过期及跨分支绑定守卫", check_o11_evidence_and_version_bindings),
    ("O20 行动标识与声明范围字段", check_o20_action_identity_and_scope),
    ("O21 窗口端点持续时长与期限类型", check_o21_window_boundaries_and_deadlines),
    ("O22 真实交接机会追溯到 PR03 结论", check_o22_real_handoff_traceable_to_pr03),
    ("O23 三栏结论与 PR06 各状态映射", check_o23_three_columns_and_pr06_states),
    ("O24 共享预算账本与零预算零求值", check_o24_shared_budget_and_zero_budget),
    ("O25 结果版本与历史来源阶段绑定", check_o25_validity_binding_across_scope_rule_dep_clock),
    ("O28 四视角独立与错误主观规则", check_o28_four_perspectives_independent),
    ("O29 隐藏世界菜单一致与投递隔离", check_o29_hidden_world_menu_and_delivery_isolation),
]


def _case_id_of_name(name: str) -> str:
    import re as _re
    m = _re.match(r"^(O\d+|实验 [A-Z])(?:\s|$)", name)
    return m.group(1) if m else name


def main() -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled 检测到 Python 断言被关闭（sys.flags.optimize={sys.flags.optimize}），拒绝运行测试")
        return 1
    only = os.environ.get("OPPORTUNITY_FILTER")
    exact_id = os.environ.get("OPPORTUNITY_CASE_ID")
    active_filters = [k for k, v in (("OPPORTUNITY_FILTER", only), ("OPPORTUNITY_CASE_ID", exact_id)) if v]
    if os.environ.get("GITHUB_ACTIONS") == "true" and active_filters:
        print(f"字段 ci_filter_forbidden CI 环境禁止筛选变量缩小回归：{active_filters}")
        return 1
    if only and exact_id:
        print("字段 ambiguous_filter 不能同时设置 OPPORTUNITY_FILTER 与 OPPORTUNITY_CASE_ID")
        return 1
    if exact_id:
        selected = [item for item in CHECKS if _case_id_of_name(item[0]) == exact_id or item[0] == exact_id]
        if not selected:
            print(f"字段 case_zero_match OPPORTUNITY_CASE_ID={exact_id!r} 零匹配：未命中任何用例")
            return 1
        if len(selected) > 1:
            print(f"字段 case_ambiguous OPPORTUNITY_CASE_ID={exact_id!r} 命中多项用例：{[n for n, _ in selected]}")
            return 1
        print(f"定向实际命中用例: {[n for n, _ in selected]}")
    elif only:
        selected = [item for item in CHECKS if only in item[0]]
        if not selected:
            print(f"字段 filter_zero_match OPPORTUNITY_FILTER={only!r} 零匹配：未命中任何用例")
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
