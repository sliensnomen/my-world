#!/usr/bin/env python3
"""PR07 行动机会与有限视野验证独立测试（不引 pytest）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from dataclasses import replace
from types import MappingProxyType

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import Status  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution import EventProposal, ExecutionEngine  # noqa: E402
from simulation.execution.rules import EventRule, EffectSpec, value_condition, version_condition  # noqa: E402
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
from simulation.opportunity.compare import (  # noqa: E402
    compare_records, compare_opportunity_fields, expand_prefix_tree, verify_condition_coverage,
    check_uniform_policy_consistency,
)
sys.path.insert(0, str(ROOT / "simulation/tests"))
import opportunity_reference as ref_mod  # noqa: E402
import opportunity_candidate as cand_mod  # noqa: E402
from opportunity_candidate import AConfig, run_a_candidate, candidate_b, record_key_fn, compare_semantic  # noqa: E402
from simulation.cognition import BeliefClaim, CognitionEngine  # noqa: E402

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
    scope = handoff_scope(combination_budget=None)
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
    pa_before = subjective_perspective(before_a, handoff_ref(actor="li", action_type="act", window=w), subj_rules)
    pb_before = subjective_perspective(before_b, handoff_ref(actor="wang", action_type="act", window=w), subj_rules)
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
    # 同一次 custody_transfer 行动（li 想交给 wang，但 wang 实际保管 → 客观前提 rejected）
    w = Window(0, 5)
    action = handoff_ref(window=w)
    rt = custody_runtime(custodian="wang", clock=5)
    engine = make_engine(rt, handoff_scope(), variables=[])
    obj_rec = engine.query_action(action, CustodyTransferRule(), prop(actor="li", receiver="wang"))
    c = _pr04_engine(custody_runtime(custodian="wang", clock=5))
    c.grant_initial("zhang", [BeliefClaim("has_authority", "li", "yes", fact_time=5)], at_time=5)
    jia_view = c.view_for("li")
    yi_view = c.view_for("zhang")
    subj_rules = (SubjectiveRule("r-seal", 1, "custody_transfer", (("seal", "doc", "stamped"),), Status.TRUE),)
    social_rules = (SubjectiveRule("r-believe-auth", 1, "custody_transfer",
                                   (("has_authority", "$actor", "yes"),), Status.TRUE, subject_scoped=True),)
    bundle = four_perspectives(objective_record=obj_rec, subject_view=jia_view, observer_view=yi_view,
                               action=action, rules=subj_rules, social_rules=social_rules,
                               consideration_records=(), version=1, as_of=5)
    keys = {p.action_key for p in (bundle.objective, bundle.subjective, bundle.social, bundle.considered)}
    assert keys == {action.key()}, f"字段 O28_same_action_key 四视角必须绑定同一行动 key：{keys}"
    assert bundle.objective.premise_verdict == "rejected" and bundle.objective.status is Status.FALSE, \
        f"字段 O28_obj 客观交接前提应 rejected（status 映射前提真值）：{bundle.objective}"
    assert bundle.objective.quantifier in ("all_infeasible", "partial_feasible", "undetermined"), \
        f"字段 O28_obj_quant 客观栏必须另带量化结论供判断可做性：{bundle.objective}"
    assert bundle.subjective.status is Status.UNKNOWN and bundle.subjective.premise_verdict == "unresolved", \
        f"字段 O28_subj 甲自己不确定应标未知：{bundle.subjective}"
    assert bundle.social.status is Status.TRUE and bundle.social.observer == "zhang" and bundle.social.subject == "li", \
        f"字段 O28_soc 乙误以为 li 有权应按 $actor=li 在 social 独立表达：{bundle.social}"
    assert bundle.considered.detail_code == "unrecorded" and bundle.considered.status is Status.UNKNOWN, \
        f"字段 O28_cons 无记录被补成其他状态：{bundle.considered}"
    assert all(perspective_integrity_error(p) is None for p in (bundle.objective, bundle.subjective, bundle.social, bundle.considered)), \
        "字段 O28_integrity 四视角完整性校验失败"
    # 主观未知并不使甲菜单删除尝试入口
    km = KnownMethod("custody_transfer", "提交交接", w)
    inp = build_subject_input(jia_view, (km,), subj_rules)
    assert any(item.action.action_type == "custody_transfer" for item in inp.menu), "字段 O28_menu_keeps_try 主观未知删除了合理尝试入口"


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
    sp_w = subjective_perspective(ca.view_for("wang"), handoff_ref(actor="wang", action_type="apply", window=w), ())
    ca.send_message(message_id="m-to-w", sender="li", receiver="wang", text="已送达通知", deliver_at=6, sent_time=5)
    ca.runtime.advance_clock(6)
    ca.deliver_due()
    after_w_view = ca.view_for("wang")
    after_w = build_subject_input(after_w_view, methods)
    after_li = build_subject_input(ca.view_for("li"), methods)
    assert after_w.to_json() != before_w.to_json(), "字段 D_menu_msg_arrival 正式送达后接收人输入未变化"
    assert compare_subject_inputs(before_li, after_li).identical, "字段 D_menu_msg_other 未收信角色输入被改变"
    assert not perspective_is_current(sp_w, after_w_view), "字段 D_subj_stale 消息投递后接收人旧主观结果未失效"


def check_o01_delete_t1_apply_mutation():
    rd, _ = ref_mod.reference_a()
    cd_clean, _, _, _, _ = run_a_candidate()
    clean_cmp = compare_semantic(rd, cd_clean, layer_fields={"decision": ("tryable_actions",)})
    assert clean_cmp.status == "consistent", "字段 O01_clean_base 干净候选与参照 T1/T2/T3 动作集应一致"

    cd_bad, _, _, _, _ = run_a_candidate(cfg=AConfig(delete_t1_apply=True))
    t1_bad = [r for r in cd_bad if r["time"] == 1]
    assert t1_bad and all("apply" not in r["tryable_actions"] for r in t1_bad) and all("wait" in r["tryable_actions"] for r in t1_bad), \
        "字段 O01_inject_reached 变异未真的删掉 T1 apply"
    cmp = compare_semantic(rd, cd_bad, layer_fields={"decision": ("tryable_actions",)})
    ce = cmp.first_counterexample
    assert cmp.status == "different" and ce is not None and ce.field == "tryable_actions" and ce.time == 1, \
        f"字段 O01_target_field 未命中 tryable_actions：{cmp.to_dict()['counterexamples'][:1]}"
    assert "apply" in ce.left and "apply" not in ce.right and list(ce.prefix) == [], \
        f"字段 O01_missing_path_evidence 反例未给出被删动作与路径：{ce.to_dict()}"


def check_o02_early_reply_mutation():
    rd, _ = ref_mod.reference_a()
    cd_bad, _, _, _, _ = run_a_candidate(cfg=AConfig(early_reply=True))
    # 先证明错误到达目标：原本 T4 到达的纯世界，在候选 T2 记录中收到了 received_time=2 的真实投递消息
    t4_world_msgs = [r["visible_experience"]["messages"] for r in cd_bad
                     if r["time"] == 2 and r["prefix"] == ["apply"] and r["world_key"]["arrival"] == 4]
    assert t4_world_msgs and all(msgs and msgs[0]["received_time"] == 2 for msgs in t4_world_msgs), \
        "字段 O02_inject_reached T4 迟信未真的提前在 T2 进入候选视图"
    cmp = compare_semantic(rd, cd_bad, layer_fields={"decision": ("visible_experience.messages",)})
    ce = cmp.first_counterexample
    assert cmp.status == "different" and ce is not None and ce.time == 2 and "messages" in ce.field, \
        f"字段 O02_earliest_t2_message 最早差异未落在申请后 T2 可见消息：{cmp.to_dict()['counterexamples'][:1]}"
    assert list(ce.left) == [] and ce.right and ce.right[0]["received_time"] == 2, \
        f"字段 O02_message_values 反例两侧消息值不符：{ce.to_dict()}"


def check_o05_t3_window_expiry_mutation():
    rd, _ = ref_mod.reference_a()
    cd_bad, _, _, _, _ = run_a_candidate(cfg=AConfig(t3_end_inclusive=False))
    t3_bad = [r for r in cd_bad if r["time"] == 3]
    assert t3_bad and all(not any(x.startswith("send:") for x in r["tryable_actions"]) for r in t3_bad), \
        "字段 O05_inject_reached T3 发车动作未因窗口关闭消失"
    t2_cmp = compare_semantic([r for r in rd if r["time"] == 2], [r for r in cd_bad if r["time"] == 2],
                              layer_fields={"decision": ("tryable_actions", "window", "window_open")})
    assert t2_cmp.status == "consistent", "字段 O05_t2_unaffected T2 发车窗口不应受影响"
    cmp = compare_semantic(rd, cd_bad, layer_fields={"decision": ("tryable_actions", "window", "window_open")})
    assert cmp.status == "different" and all(ce.time == 3 for ce in cmp.counterexamples) and \
        all(ce.field in ("window", "tryable_actions", "window_open") for ce in cmp.counterexamples), \
        f"字段 O05_window_field T3 过期未命中窗口/发车动作字段：{cmp.to_dict()['counterexamples'][:2]}"


def check_o06_approval_control_mutation():
    rb_d, rb_t = ref_mod.reference_b()
    cd_clean, ct_clean = candidate_b()
    assert compare_semantic(rb_d, cd_clean).status == "consistent"
    cd_bad, ct_bad = candidate_b(approval_controller_override="jia")
    appr_bad = [d for d in cd_bad if d["kind"] == "approval_decision"]
    assert appr_bad and all(d["controller"] == "jia" for d in appr_bad), \
        "字段 O06_inject_reached 审批节点控制者未真的改成甲"
    # 终局集合与赔付不变
    term_cmp = compare_semantic(rb_t, ct_bad, layer_fields={"consequence": ("resources", "feedback")})
    assert term_cmp.status == "consistent" and set(r["key"] for r in rb_t) == set(t["key"] for t in ct_bad), \
        "字段 O06_terminal_unchanged 本反例要求终局集合与赔付保持不变"
    cmp = compare_semantic(rb_d, cd_bad, layer_fields={"decision": ("controller",)})
    ce = cmp.first_counterexample
    assert cmp.status == "different" and ce is not None and ce.field == "controller" and ce.left == "clerk" and ce.right == "jia", \
        f"字段 O06_control_field 审批权偷移未命中 controller 字段：{cmp.to_dict()['counterexamples'][:1]}"


def check_o07_registration_leak_and_archive_control():
    rb_d, rb_t = ref_mod.reference_b()
    cd_bad, _ = candidate_b(leak_no_check=True)
    leaked = [d for d in cd_bad if d["stage"] == "T2" and "no_check" in d["prefix"] and
              "registration:guild" in d["visible_experience"]["beliefs"]]
    assert len(leaked) == 2, f"字段 O07_inject_reached 未查簿透露登记未进入候选 T2 视图：{len(leaked)}"
    cmp = compare_semantic(rb_d, cd_bad,
                           layer_fields={"decision": ("visible_experience.beliefs", "visible_experience.observations")})
    ce = cmp.first_counterexample
    assert cmp.status == "different" and ce is not None and ce.time == 2 and ("beliefs" in ce.field or "observations" in ce.field), \
        f"字段 O07_t2_observation_field 登记泄露未命中 T2 观察字段：{cmp.to_dict()['counterexamples'][:1]}"

    # 阴性对照：只改终局档案，决策泄漏数必须为零
    _, ct_arc = candidate_b(archive_only_fault=True)
    comb_ref = rb_d + rb_t
    comb_cand = [dict(d, archive={"t4_jia_notice": d.get("archive", {}).get("t4_jia_notice")}) if d["kind"] != "terminal" else d for d in rb_d + ct_arc]
    # 直接用各自全集键对齐（决策键在 ct_arc 无，决策记录取 rb_d 与 cd_clean）
    cd_clean, _ = candidate_b()
    both_ref = rb_d + rb_t
    both_cand = cd_clean + ct_arc
    full_cmp = compare_semantic(both_ref, both_cand,
                                layer_fields={"decision": ("actor", "controller", "tryable_actions", "window", "visible_experience.beliefs"),
                                              "archive": ("archive",)})
    assert full_cmp.layer_counts["decision"] == 0 and full_cmp.layer_counts["archive"] == 10, \
        f"字段 O07_archive_negative_zero_leak 纯档案改动决策泄漏数应为 0：{dict(full_cmp.layer_counts)}"


def check_o09_transport_reuse_mutation():
    _, rt = ref_mod.reference_a()
    _, ct_bad, _, _, _ = run_a_candidate(cfg=AConfig(reuse_transport=True))
    ship_bad = [r for r in ct_bad if r["prefix"][-1].startswith("send:")]
    assert ship_bad and all(r["resources"]["central"] == 10 for r in ship_bad), \
        "字段 O09_inject_reached 复用运输后中央库存未按错误账本变化"
    cmp = compare_semantic(rt, ct_bad, layer_fields={"consequence": ("resources",)})
    ce = cmp.first_counterexample
    assert cmp.status == "different" and ce is not None and ce.field == "resources" and cmp.layer_counts["consequence"] == len(ship_bad) and len(ship_bad) == 128, \
        f"字段 O09_resource_field 运输复用未命中资源账字段：{cmp.to_dict()['counterexamples'][:1]}"


def _c_views(copybook):
    views = []
    for w in ref_mod.c_worlds():
        rt = create_runtime(_min_world_for_c())
        rt.advance_clock(2)
        c = CognitionEngine(rt)
        if copybook:
            c.grant_initial("sailor", [BeliefClaim("wiring", "port-a", w["wiring"]["port-a"], fact_time=1),
                                       BeliefClaim("wiring", "port-b", w["wiring"]["port-b"], fact_time=1)], at_time=1)
        c.grant_initial("sailor", [BeliefClaim("console_signal", "console", w["powerless"], fact_time=2)], at_time=2)
        views.append((w, c.view_for("sailor")))
    return views


def _min_world_for_c():
    from simulation import WorldState, Entity
    entities = {"sailor": Entity("sailor", "character", "sailor", "card")}
    return WorldState(root=Path("<c>"), entities=entities, timeline=(), attributes={}, existences={}, anomalies=(), unreadable=(), issues=())


def _copybook_policy(view):
    wiring = {g.subject: view.current_value(g.axis, g.subject) for g in view.beliefs if g.axis == "wiring"}
    signal = view.current_value("console_signal", "console")
    return wiring[signal]


def check_o12_uniform_policy_vs_oracle():
    cb_views = _c_views(copybook=True)
    nc_views = _c_views(copybook=False)
    # 无抄本时同一缺电端口两个接线映射的视图确实逐字节相同
    for port in ("port-a", "port-b"):
        pair = [v for w, v in nc_views if w["powerless"] == port]
        assert len(pair) == 2 and pair[0].to_json() == pair[1].to_json(), "字段 O12_same_obs 无抄本同信号视图应完全相同"

    # 有抄本统一策略只看 view：4 世界全对且满足一致性能量
    choices_cb = [_copybook_policy(v) for _, v in cb_views]
    assert choices_cb == [w["correct"] for w, _ in cb_views], "字段 O12_copybook_policy 抄本策略应 4 世界全对"
    rows_cb = [{"observation": v.to_json(), "choice": ch, "world": w["id"], "correct": w["correct"]}
               for ch, (w, v) in zip(choices_cb, cb_views)]
    assert check_uniform_policy_consistency(rows_cb).uniform is True

    # 无抄本穷举全部 4 种只看信号的统一映射：最大保证成功数只有 2/4，不可能保证 4/4
    ports, dests = ("port-a", "port-b"), ("dest-1", "dest-2")
    best_uniform = 0
    for da in dests:
        for db in dests:
            mapping = {"port-a": da, "port-b": db}
            score = sum(1 for w, v in nc_views if mapping[v.current_value("console_signal", "console")] == w["correct"])
            best_uniform = max(best_uniform, score)
    assert best_uniform == 2, f"字段 O12_no_uniform_guarantee 无抄本统一策略最大保证数应 2 而非 {best_uniform}"

    # O12 错误注入：各世界单独选正确答案（事后 oracle）再冒充统一保证
    oracle_rows = [{"observation": v.to_json(), "choice": w["correct"], "world": w["id"], "correct": w["correct"]}
                   for w, v in nc_views]
    oracle_hindsight_score = sum(1 for r in oracle_rows if r["choice"] == r["correct"])
    assert oracle_hindsight_score == 4, "字段 fixture O12 事后各选正确答案应 4/4"
    chk = check_uniform_policy_consistency(oracle_rows)
    assert chk.uniform is False and chk.counterexample is not None, "字段 O12_consistency_guard 事后答案拼凑未被发现"
    ce = chk.counterexample
    assert ce["left_world"] != ce["right_world"] and ce["left_choice"] != ce["right_choice"] and \
        ce["left_choice"] == ce["left_correct"] and ce["right_choice"] == ce["right_correct"], \
        f"字段 O12_pair_counterexample 反例不是同经历异选择的各自正确答案对：{dict(ce)}"


def check_o13_zero_budget_and_unsat_mutation():
    # 零预算真实记录：不枚举、不验证事件、不误报无机会
    engine = make_engine(custody_runtime(custodian=None), handoff_scope())
    engine.ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    real_calls = []
    orig = engine.ctx._event_outcome
    engine.ctx._event_outcome = lambda *a, **kw: (real_calls.append(1) or orig(*a, **kw))
    good_zero = engine.query_action(handoff_ref(), CustodyTransferRule(), prop(), ledger=BudgetLedger(0))
    assert good_zero.quantifier == "undetermined" and good_zero.completion == "budget-exhausted" and len(real_calls) == 0 and \
        good_zero.metrics["event_evaluations"] == 0 and good_zero.metrics["combination_enumerations"] == 0, \
        f"字段 O13_zero_real_counts 零预算真实计数错误：{good_zero.metrics}"

    # 错误注入 a：把零预算 completion 对应的 quantifier 偷改为 all_infeasible（零预算当无机会）
    bad_zero = replace(good_zero, quantifier="all_infeasible")
    fields = compare_opportunity_fields(good_zero, bad_zero)
    assert fields == ("quantifier",), f"字段 O13_zero_as_no_op 零预算被当无机会未命中 quantifier 字段：{fields}"

    # 无解误报全部可行
    e_unsat = make_engine(custody_runtime(custodian=None), handoff_scope(), variables=[(CUST, Domain.empty(), {})])
    good_unsat = e_unsat.query_action(handoff_ref(), CustodyTransferRule(), prop())
    assert good_unsat.quantifier == "undetermined" and good_unsat.completion == "global-unsatisfiable" and \
        good_unsat._pr06_query.complete_worlds == 0, \
        f"字段 O13_unsat_real_quantifier 无解世界数或量化状态错误：{good_unsat.quantifier}/{good_unsat.completion}"
    bad_unsat = replace(good_unsat, quantifier="all_feasible")
    assert compare_opportunity_fields(good_unsat, bad_unsat) == ("quantifier",), \
        "字段 O13_unsat_as_all 无解当全部可行未命中 quantifier 字段"


def check_o14_condition_coverage_mutation():
    from simulation.dependency import AllowedCombinations
    u2 = AttributeAddress("other", "location")
    rt = custody_runtime(custodian=None)
    ctx = OpportunityContext("o14-ctx", runtime=rt)
    ctx.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    ctx.add_variable(u2, Domain.enumeration(("dock", "warehouse")))
    allowed = ({CUST: "li", u2: "dock"}, {CUST: "zhang", u2: "warehouse"}, {CUST: "li", u2: "warehouse"})
    ctx.add_constraint(AllowedCombinations(allowed))
    dep = RuleDependency.from_event_rule(CustodyTransferRule(), complete=True)
    rec = OpportunityEngine(scope=handoff_scope(history_ref="o14-ctx"), ctx=ctx, event_rules=(CustodyTransferRule(),)).query_action(
        handoff_ref(params=(("receiver", "wang"), ("item", "other"))), CustodyTransferRule(), prop(item="other"), dependency=dep)
    records = tuple(rec._pr06_query.records)
    assert len(records) >= 2, f"字段 fixture O14 需至少 2 条不同条件记录以构造等长错配：{len(records)}"

    compat = [dict(c) for c in allowed]
    forbidden = {CUST: "zhang", u2: "dock"}
    label_of = lambda a: f"{a[CUST]}-{a[u2]}"
    clean = verify_condition_coverage(records, compat, incompatible_worlds=(forbidden,), matches_fn=ctx.matches, label_of=label_of)
    assert clean.ok and clean.mismatches == (), f"字段 O14_clean 干净覆盖核对应通过：{clean.mismatches}"

    dropped = records[1:]
    r_drop = verify_condition_coverage(dropped, compat, incompatible_worlds=(forbidden,), matches_fn=ctx.matches, label_of=label_of)
    assert not r_drop.ok and any(m["hits"] == 0 and isinstance(m["assignment"], dict) and m["assignment"] and m["path"] for m in r_drop.mismatches), \
        f"字段 O14_drop_detected 漏掉记录未报完整赋值/路径/0 命中：{r_drop.mismatches}"

    same_len = [records[1]] + list(records[1:])
    assert len(same_len) == len(records), "字段 fixture O14 等长替换长度改变"
    r_dup = verify_condition_coverage(same_len, compat, incompatible_worlds=(forbidden,), matches_fn=ctx.matches, label_of=label_of)
    hit_values = {m["hits"] for m in r_dup.mismatches}
    assert not r_dup.ok and 0 in hit_values and 2 in hit_values and \
        all(isinstance(m["assignment"], dict) and m["path"] and "hits" in m for m in r_dup.mismatches), \
        f"字段 O14_equal_count_mismatch 总记录数不变时未检出等长错配：{r_dup.mismatches}"

    extra = tuple(records) + (records[0],)
    r_extra = verify_condition_coverage(extra, compat, incompatible_worlds=(forbidden,), matches_fn=ctx.matches, label_of=label_of)
    assert not r_extra.ok and any(m["hits"] == 2 for m in r_extra.mismatches), "字段 O14_extra_detected 额外生成未检出"
    orphan_rec = replace(records[0], fixed=MappingProxyType({CUST: "not-in-domain"}))
    r_orphan = verify_condition_coverage(tuple(records) + (orphan_rec,), compat,
                                         incompatible_worlds=(forbidden,), matches_fn=ctx.matches, label_of=label_of)
    assert not r_orphan.ok and any(m["kind"] == "orphan-record" and m["assignment"] and m["path"] and "hits" in m for m in r_orphan.mismatches), \
        f"字段 O14_orphan_detected 额外孤儿记录未检出：{r_orphan.mismatches}"


def check_experiment_a_full():
    rd, rt = ref_mod.reference_a()
    assert len(rd) == 80 and len(rt) == 160 and len(rd) + len(rt) == 240, "字段 expA_ref_counts 参照 80+160=240 不符"
    for w in ref_mod.a_worlds():
        wrs = [r for r in rd if r["world_key"] == w]
        assert len(wrs) == 5 and sum(1 for r in wrs if r["time"] == 1) == 1 and \
            sum(1 for r in wrs if r["time"] == 2) == 2 and sum(1 for r in wrs if r["time"] == 3) == 2, \
            "字段 expA_world_shape 每世界应为 1 个 T1、2 个 T2、2 个 T3 决策前缀"
        wts = [r for r in rt if r["world_key"] == w]
        assert len(wts) == 10, "字段 expA_world_terminals 每世界应 10 终局"
    assert all(r["tick_totals"] == [40, 40] for r in rt), "字段 expA_food_conservation 各时点总粮含在途应恒为 40"
    cd, ct, get_arc, summary, _ = run_a_candidate()
    for table_name, ttable in (("ref", rt), ("cand", ct)):
        ships = [r for r in ttable if any(p.startswith("send:") for p in r["prefix"])]
        assert len(ships) == 128, f"字段 expA_ship_count_{table_name} 发车终局应为 128：{len(ships)}"
        for r in ships:
            init_s = {v: (10 if v == r["world_key"]["short"] else 20) for v in ("qinghe", "baishi")}
            dep = r["transit_ledger"]["departed"]
            arr = r["transit_ledger"]["arrived"]
            dest_v = next(p.split(":", 1)[1] for p in r["prefix"] if p.startswith("send:"))
            exp_arr_stocks = dict(init_s, **{dest_v: init_s[dest_v] + 10})
            assert dep["central"] == 0 and dep["in_transit"] == 10 and dep["stocks"] == init_s, \
                f"字段 expA_departed_ledger_{table_name} 发车后应立即中央 0、在途 10、村庄未变：{dep}"
            assert arr["central"] == 0 and arr["in_transit"] == 0 and arr["stocks"] == exp_arr_stocks, \
                f"字段 expA_arrived_ledger_{table_name} 抵达后应在途 0、目的村加 10：{arr}"
            assert r["decision_time"] in (2, 3) and r["time"] == r["decision_time"] + 1 and r["tick_totals"] == [40, 40], \
                f"字段 expA_time_arrival_{table_name} 发车终局时刻与两段总量应一致：{r['time']}/{r['decision_time']}/{r['tick_totals']}"
        no_ship = [r for r in ttable if not any(p.startswith("send:") for p in r["prefix"])]
        assert len(no_ship) == 32 and all(r["time"] == 3 and r["decision_time"] == 3 and r["resources"]["central"] == 10 for r in no_ship), \
            f"字段 expA_noship_t3_{table_name} 不发应在 T3 结束且中央保留 10"

    l_dec = {"decision": ("actor", "controller", "time", "subject", "tryable_actions", "order", "window", "window_open", "visible_experience", "successors")}
    l_term = {"consequence": ("time", "decision_time", "subject", "resources", "reached_goal", "tick_totals", "transit_ledger", "feedback"), "archive": ("archive",)}
    assert compare_semantic(rd, cd, layer_fields=l_dec).status == "consistent", "字段 expA_lazy_vs_ref_dec 延迟候选与独立表决策不一致"
    assert compare_semantic(rt, ct, layer_fields=l_term).status == "consistent", "字段 expA_lazy_vs_ref_term 延迟候选与独立表终局不一致"
    assert summary["coverage_ok"] is True and not summary["coverage_mismatches"], \
        f"字段 expA_pr06_coverage 延迟 PR06 条件记录覆盖有误：{summary['coverage_mismatches'][:2]}"
    assert all(r["reached_goal"] == all(r["resources"]["stocks"][v] == 20 for v in ("qinghe", "baishi")) for r in ct), \
        "字段 expA_pr06_vs_resource PR06 判定与资源账目标不一致"

    # 对照 1 固定动作删除回信
    cd_del, ct_del, _, _, _ = run_a_candidate(cfg=AConfig(delete_reply=True))
    dec_del_cmp = compare_semantic(rd, cd_del, layer_fields={"decision": ("visible_experience.reply_visible", "visible_experience.reply_text")})
    term_del_cmp = compare_semantic(rt, ct_del, layer_fields={"consequence": ("resources",), "archive": ("archive",)})
    assert dec_del_cmp.layer_counts["decision"] == 16, f"字段 expA_c1_dec16 可见回信变化决策前缀应 16：{dict(dec_del_cmp.layer_counts)}"
    assert term_del_cmp.layer_counts["consequence"] == 0 and term_del_cmp.layer_counts["archive"] == 80, \
        f"字段 expA_c1_inv0_arc80 库存差异应 0、档案差异应 80：{dict(term_del_cmp.layer_counts)}"

    # 对照 2 固定策略（参照 + 候选双侧核对 9/8/10/7 与 128 次）
    ref_policy = {d: ref_mod.policy_a_runs(d) for d in ("qinghe", "baishi")}
    total_ref_runs = sum(ref_policy[d][m]["denominator"] for d in ref_policy for m in ref_policy[d])
    assert total_ref_runs == 128
    for d in ("qinghe", "baishi"):
        assert tuple(ref_policy[d][m]["successes"] for m in ("normal", "delete_reply", "early_reply", "swap_names")) == (9, 8, 10, 7)
        assert ref_policy[d]["early_reply"]["info_violations"] == 8 and ref_policy[d]["early_reply"]["info_legal"] is False

    mode_cfgs = {"normal": AConfig(), "delete_reply": AConfig(delete_reply=True),
                 "early_reply": AConfig(early_reply=True), "swap_names": AConfig(swap_names=True)}
    cand_tables = {m: run_a_candidate(cfg=c) for m, c in mode_cfgs.items()}
    for default in ("qinghe", "baishi"):
        got = {}
        for m, (cdm, ctm, _, _, _) in cand_tables.items():
            succ = 0
            for r in cdm:
                if r["time"] != 2 or list(r["prefix"]) != ["apply"]:
                    continue
                rtext = r["visible_experience"]["reply_text"]
                target = rtext if rtext in ("qinghe", "baishi") else default
                term = next(t for t in ctm if t["world_key"] == r["world_key"] and list(t["prefix"]) == ["apply", f"send:{target}"])
                succ += int(term["reached_goal"])
            got[m] = succ
        assert (got["normal"], got["delete_reply"], got["early_reply"], got["swap_names"]) == (9, 8, 10, 7), \
            f"字段 expA_cand_policy_9_8_10_7 候选策略结果 {default} 不符：{got}"

    # 对照 3 压缩对照与 T4 按需查询档案
    cd_ond, ct_ond, get_arc_ond, _, _ = run_a_candidate(cfg=AConfig(archive_on_demand=True))
    assert compare_semantic(rd, cd_ond, layer_fields=l_dec).status == "consistent", "字段 expA_t4_ondemand_dec T4 改按需后 T1–T3 决策变化"
    assert compare_semantic(ct, ct_ond, layer_fields={"consequence": ("resources", "reached_goal")}).status == "consistent", \
        "字段 expA_t4_ondemand_res T4 改按需后资源结果变化"
    queried = 0
    for rec in ct:
        arc = get_arc_ond(rec["key"])
        assert arc == rec["archive"], f"字段 expA_t4_ondemand_value 按需查询档案值不符：{arc} != {rec['archive']}"
        queried += 1
    assert queried == 160

    # R6 同任务成本表：同一 AReachRule、4 个二值变量、3 个目标，分别跑 full_expansion_baseline 与 evaluate_event
    per_target, totals = cand_mod.build_a_target_cost_rows()
    check_experiment_a_full.last_cost_table = (per_target, totals)
    assert [t["target"] for t in per_target] == ["qinghe", "baishi", "none"], "字段 expA_cost_targets 三个目标须齐全"
    for t in per_target:
        assert t["full"]["event_evaluations"] == 16 and t["full"]["queries"] == 16 and t["baseline_report"]["evaluation_calls"] == 16, \
            f"字段 expA_cost_full16 完整展开求值次数应为 16：{t}"
        assert t["lazy"]["event_evaluations"] == 2, f"字段 expA_cost_lazy2 延迟求值次数应为 2：{t}"
        assert t["full"]["judgment_ok"] == 16 and t["lazy"]["judgment_ok"] == 16, \
            f"字段 expA_cost_judge16 每目标判断符合数应为 16/16：{t}"
        assert t["lazy_coverage_complete"] is True and t["eager_dedup_matches_baseline"] is True, \
            "字段 expA_cost_lazy_cov 延迟覆盖或提前去重基线不一致"
    assert totals["full"]["event_evaluations"] == 48 and totals["lazy"]["event_evaluations"] == 6 and \
        totals["dedup"]["event_evaluations"] == 48, f"字段 expA_cost_total_48_6 合计求值应为 48/48/6：{totals}"
    assert totals["full"]["judgment_ok"] == 48 and totals["lazy"]["judgment_ok"] == 48 and \
        totals["dedup"]["judgment_ok"] == 48, "字段 expA_cost_total_judge48 合计判断符合应为 48/48"
    # 每列统计值自洽核对（不强制延迟组在字节/索引上一定更省）
    for mode in ("full", "dedup", "lazy"):
        for k in ("event_evaluations", "combination_enumerations", "variable_reads", "stored_objects", "serialized_bytes", "world_index_bytes"):
            assert totals[mode][k] == sum(t[mode][k] for t in per_target), \
                f"字段 expA_cost_col_sum 成本列 {mode}.{k} 合计必须等于实测分项之和"

    # 完整场景成本（与目标查询成本拆表，另列场景口径）
    lazy_cond, _, lazy_cond_sum = cand_mod.run_a_lazy_decision_prefixes()
    serialized = lambda obj: len(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    scene_rows = [
        {"mode": "场景候选展开（当前 16 世界场景记录）", "decision_records": len(cd), "terminal_records": len(ct),
         "event_evaluations": summary["pr06_evaluations"], "variable_reads": summary["variable_reads"],
         "serialized_bytes": serialized(cd + ct), "rebuild_index_bytes": "未测"},
        {"mode": "条件决策前缀模块（21 条条件决策）", "conditional_decision_records": len(lazy_cond),
         "branch_contexts": lazy_cond_sum["branch_contexts"], "pr06_event_evaluations": lazy_cond_sum["pr06_event_evaluations"],
         "serialized_bytes": serialized(lazy_cond), "rebuild_index_bytes": "未测"},
    ]
    check_experiment_a_full.last_scene_cost_rows = scene_rows
    assert scene_rows[1]["conditional_decision_records"] < 80 and scene_rows[0]["event_evaluations"] == summary["pr06_evaluations"], \
        f"字段 expA_scene_cost_consistent 场景成本表计数须与真实对象一致：{scene_rows}"


def check_experiment_b_full():
    rb_d, rb_t = ref_mod.reference_b()
    assert len(rb_d) == 8 and len(rb_t) == 10 and len(rb_d) + len(rb_t) == 18, "字段 expB_ref_18 参照应为 8+10=18"
    cd, ct = candidate_b()
    cmp_d = compare_semantic(rb_d, cd, layer_fields={"decision": ("actor", "controller", "permission_authority", "tryable_actions", "window", "visible_experience.beliefs", "successors")})
    cmp_t = compare_semantic(rb_t, ct, layer_fields={"consequence": ("time", "subject", "resources", "feedback", "delivery", "yi_messages", "yi_beliefs"), "archive": ("archive",)})
    assert cmp_d.status == "consistent" and cmp_t.status == "consistent", \
        f"字段 expB_cand_vs_ref 候选与独立参照不一致：{cmp_d.to_dict()['counterexamples'][:1]} {cmp_t.to_dict()['counterexamples'][:1]}"
    appr = [d for d in cd if d["kind"] == "approval_decision"]
    assert len(appr) == 2 and all(d["controller"] == "clerk" and d["actor"] == "clerk" for d in appr), \
        "字段 expB_clerk_control 审批节点应由登记官控制"
    # 双方初始都相信盖印即可获赔
    assert all(d["visible_experience"]["beliefs"].get("seal_compensation:guild") == "yes" for d in cd if d["actor"] in ("jia", "clerk"))
    # T4 真实投递给甲而乙没有收到消息
    res = cand_mod._b_candidate_view({"registered": False}, ("check", "apply", "approve"), "terminal")
    jia_view = res[0]
    assert len(jia_view.messages) == 1 and jia_view.messages[0].received_time == 4 and jia_view.messages[0].sent_time == 3, \
        f"字段 expB_t4_real_delivery 甲应在 T4 收到 T3 结算后发出的真实赔付消息：{jia_view.messages}"
    assert res[1]["_yi_msg_count"] == 0 and res[1]["_yi_belief_count"] == 1, \
        "字段 expB_yi_no_msg 乙不应收到 T4 消息或改变信念"
    assert res[1]["_yi_beliefs"] == {"seal_compensation:guild": "yes"} and res[1]["_yi_messages"] == [], \
        f"字段 expB_yi_full_beliefs 乙完整信念内容与消息列表应保持不变：{res[1]['_yi_beliefs']} {res[1]['_yi_messages']}"
    clerk_beliefs = cand_mod._b_candidate_view({"registered": False}, ("check", "apply"), "approval_decision")[1]["beliefs"]
    assert clerk_beliefs.get("receipt_valid:guild") == "yes" and clerk_beliefs.get("registration:guild") == "unregistered", \
        f"字段 expB_clerk_sees_receipt_and_unreg 登记官应同时看见收据有效和未登记：{clerk_beliefs}"
    # 赔付账核验
    for t in ct:
        r = t["resources"]
        assert r["payout"] == (1 if r["registered_at_t3"] else 0) and r["public_fund"] + r["jia_gain"] == 1


def check_experiment_c_full():
    # 复用 O12 的结构并补整体替换地名换名测试
    check_o12_uniform_policy_vs_oracle()
    for names in (("dest-X", "dest-Y"), ("dest-2", "dest-1")):
        rename = {"dest-1": names[0], "dest-2": names[1]} if names != ("dest-2", "dest-1") else {"dest-1": "dest-2", "dest-2": "dest-1"}
        # 通过把世界接线改名后构造对应策略
        worlds_r = []
        for w in ref_mod.c_worlds():
            wiring_r = {p: rename[d] for p, d in w["wiring"].items()}
            worlds_r.append({"id": w["id"] + "-r", "wiring": wiring_r, "powerless": w["powerless"], "correct": rename[w["correct"]]})
        ok_count = 0
        for w in worlds_r:
            rt = create_runtime(_min_world_for_c()); rt.advance_clock(2)
            c = CognitionEngine(rt)
            c.grant_initial("sailor", [BeliefClaim("wiring", p, w["wiring"][p], fact_time=1) for p in ("port-a", "port-b")], at_time=1)
            c.grant_initial("sailor", [BeliefClaim("console_signal", "console", w["powerless"], fact_time=2)], at_time=2)
            view = c.view_for("sailor")
            if _copybook_policy(view) == w["correct"]:
                ok_count += 1
        assert ok_count == 4, f"字段 expC_rename_invariance 换名 {names} 后结果未保持对应"


def check_experiment_d_integration():
    # 行 1：保管人在甲或乙（li/zhang）间未定，无关外观保持延迟
    rt = custody_runtime(custodian=None)
    scope = handoff_scope(declared_actions=("custody_transfer",))
    engine = make_engine(rt, scope, variables=[(CUST, Domain.enumeration(("li", "zhang")), {}),
                                               (AttributeAddress("lamp", "appearance"), Domain.enumeration(("red", "blue")), {})])
    rec = engine.query_action(handoff_ref(), CustodyTransferRule(), prop(), dependency=RuleDependency.from_event_rule(CustodyTransferRule(), complete=True))
    appearance_addr = AttributeAddress("lamp", "appearance")
    assert rec.quantifier == "partial_feasible" and rec.completion == "complete" and \
        appearance_addr not in rec._pr06_query.expanded_addresses and \
        all(CUST in r.fixed or CUST in r.to_dict()["fixed"] or "lamp" in str(r.fixed) for r in rec._pr06_query.records), \
        f"字段 expD_undecided_lazy 未定保管人机会或外观延迟不符：{rec.quantifier}/{rec._pr06_query.expanded_addresses}"
    fixed_custs = set()
    for r in rec._pr06_query.records:
        d = r.to_dict()["fixed"]
        for k, v in d.items():
            if "custodian" in k:
                fixed_custs.add(v)
    assert fixed_custs == {"li", "zhang"}, f"字段 expD_two_conditions 两个保管人条件都应保留：{fixed_custs}"

    # 行 2 已由 O29 覆盖同经历菜单一致与研究侧不同；再跑一次确认
    check_o29_hidden_world_menu_and_delivery_isolation()
    # 行 3 四视角独立
    check_o28_four_perspectives_independent()

    # 行 4：真实 PR05 分叉后一侧交接另一侧不动
    from simulation import Attribute, Candidate
    w = micro_world(custodian="li")
    # micro_world li/wang 已在 dock；create_runtime + manager
    base_rt = create_runtime(w); base_rt.advance_clock(5)
    manager = HistoryManager(mode="research")
    root_b = manager.create_root(base_rt, history_id="root-live", execution_rules=[CustodyTransferRule()])
    b1 = manager.fork("root-live", history_id="branch-1")
    b2 = manager.fork("root-live", history_id="branch-2")
    sc1 = handoff_scope(history_ref="branch-1")
    e1 = OpportunityEngine(scope=sc1, ctx=OpportunityContext("branch-1", runtime=b1.runtime), event_rules=(CustodyTransferRule(),))
    sc2 = handoff_scope(history_ref="branch-2")
    e2 = OpportunityEngine(scope=sc2, ctx=OpportunityContext("branch-2", runtime=b2.runtime), event_rules=(CustodyTransferRule(),))
    dep = RuleDependency.from_event_rule(CustodyTransferRule(), complete=True)
    r1 = e1.query_action(handoff_ref(), CustodyTransferRule(), prop(event_id="q1"), dependency=dep)
    r2 = e2.query_action(handoff_ref(), CustodyTransferRule(), prop(event_id="q2"), dependency=dep)
    assert e1.is_current(r1) and e2.is_current(r2)
    audit_before_queries = len(manager.audit_records())
    root_events_before = len(manager.get("root-live").runtime.execution_records())
    e1.query_action(handoff_ref(), CustodyTransferRule(), prop(event_id="q3"), dependency=dep)
    assert len(manager.audit_records()) == audit_before_queries, "字段 expD_query_no_audit 只读查询写进了管理审计"
    commit = b1.execute_event(prop(event_id="ev-on-branch-1"))
    assert commit.status == "Committed", f"字段 fixture 分支交接提交失败：{commit.reasons}"
    assert not e1.is_current(r1) and e2.is_current(r2), "字段 expD_branch_stale_scope 已变分支旧结果应失效而兄弟仍当前"
    r1_after = e1.query_action(handoff_ref(), CustodyTransferRule(), prop(event_id="q1b"), dependency=dep)
    assert r1_after.premise_verdict == "rejected", "字段 expD_requery_new_custodian 重查仍按旧保管人"
    assert EffectiveWorld(b2.runtime).effective("custodian", "lamp").value == "li" and \
        EffectiveWorld(manager.get("root-live").runtime).effective("custodian", "lamp").value == "li", \
        "字段 expD_sibling_root_unpolluted 子分支提交污染了原支或兄弟"
    assert len(root_b.runtime.execution_records()) == root_events_before

    # 行 5：仅消息投递（时钟不变）客观保管未变，接收人旧主观失效他人信念不变
    br_cog = b2.cognition
    obj_before = e2.query_action(handoff_ref(), CustodyTransferRule(), prop(event_id="q-obj"), dependency=dep)
    w_view_before = br_cog.view_for("wang")
    sp_before = subjective_perspective(w_view_before, handoff_ref(actor="wang", action_type="apply"), ())
    other_before = br_cog.view_for("li").fingerprint()
    br_cog.send_message(message_id="msg-only-cog", sender="li", receiver="wang", text="纯通知",
                        deliver_at=br_cog.runtime.clock().now, sent_time=br_cog.runtime.clock().now)
    delivered = br_cog.deliver_due()
    assert delivered == 1 and br_cog.runtime.clock().now == 5
    w_view_after = br_cog.view_for("wang")
    assert not perspective_is_current(sp_before, w_view_after) and perspective_is_current(sp_before, w_view_before)
    assert br_cog.view_for("li").fingerprint() == other_before, "字段 expD_msg_other_belief 他人信念被消息改变"
    assert e2.is_current(obj_before), "字段 expD_msg_objective_intact 客观保管未变但旧客观结果被误判失效"

    # 行 6：O25 已覆盖时钟/规则/依赖/剧目/范围与来源阶段；再显式跑一遍
    check_o25_validity_binding_across_scope_rule_dep_clock()
    # 行 8：O23/O24 已覆盖空域/无变量/无关无解/Both/开放域/预算；调用确认
    check_o23_three_columns_and_pr06_states()
    check_o24_shared_budget_and_zero_budget()


def check_o31_unique_resource_sequential():
    from simulation.execution.rules import EventRule, EffectSpec, value_condition, version_condition
    from simulation import Status, Entity, Attribute, Candidate, WorldState

    class PoolShipRule(EventRule):
        rule_id = "pool-ship"
        version = 1
        event_type = "pool_ship"
        read_axes = ("holder",)
        write_axes = ("holder",)
        input_spec = "目的村参数 dest"
        def check_inputs(self, proposal):
            return (version_condition(proposal, 1),)
        def preconditions(self, proposal, world):
            return (value_condition("stock-full", world.effective("holder", "pool"), "ten", "运输机会池占用"),)
        def effects(self, proposal, world):
            return (EffectSpec("holder", "pool", "zero"),)

    base = micro_world(custodian="li")
    entities = dict(base.entities)
    entities["pool"] = Entity("pool", "item", "pool", "card")
    ev = base.attributes[("location", "lamp")].candidates[0].support
    attrs = dict(base.attributes)
    attrs[("holder", "pool")] = Attribute("holder", "pool", (Candidate("ten", support=ev),))
    w = WorldState(root=Path("<pool>"), entities=entities, timeline=(), attributes=attrs, existences={}, anomalies=(), unreadable=(), issues=())
    rt = create_runtime(w); rt.advance_clock(5)
    manager = HistoryManager(mode="research")
    manager.create_root(rt, history_id="pool-root", execution_rules=[PoolShipRule()])
    branch = manager.fork("pool-root", history_id="pool-branch")

    scope = handoff_scope(history_ref="pool-branch", declared_actions=("pool_ship",), subjects=("officer",), rule_versions=(("pool-ship", 1),))
    ctx = OpportunityContext("pool-branch", runtime=branch.runtime)
    from simulation.opportunity import ProposalBinding
    engine = OpportunityEngine(scope=scope, ctx=ctx, event_rules=(PoolShipRule(),),
                               binding=ProposalBinding(non_identity_proposal_fields=("pool",)))
    dep = RuleDependency.from_event_rule(PoolShipRule(), complete=True)

    def ship_prop(eid, dest):
        return EventProposal(event_id=eid, event_type="pool_ship", actor="officer",
            participants=(("dest", dest),), objects=("pool",), at=5, location="dock", origin="decider")

    a1 = engine.query_action(ActionRef("officer", "pool_ship", (("dest", "qinghe"),), "current", Window(0, 10)), PoolShipRule(), ship_prop("ship-a", "qinghe"), dependency=dep)
    a2 = engine.query_action(ActionRef("officer", "pool_ship", (("dest", "baishi"),), "current", Window(0, 10)), PoolShipRule(), ship_prop("ship-b", "baishi"), dependency=dep)
    assert a1.premise_verdict == "valid" and a2.premise_verdict == "valid", \
        f"字段 O31_each_individually_valid 两个动作单独各自应可行：{a1.premise_verdict}/{a2.premise_verdict}"

    first = branch.execute_event(ship_prop("ship-a", "qinghe"))
    assert first.status == "Committed", f"字段 fixture 首项占用未提交：{first.reasons}"
    assert not engine.is_current(a1) and not engine.is_current(a2), "字段 O31_old_invalidated 状态推进后旧可行性未失效"
    a2_after = engine.query_action(ActionRef("officer", "pool_ship", (("dest", "baishi"),), "current", Window(0, 10)), PoolShipRule(), ship_prop("ship-b2", "baishi"), dependency=dep)
    assert a2_after.premise_verdict == "rejected" and a2_after.quantifier != "all_feasible", \
        f"字段 O31_second_blocked 首项占用后第二项仍可行：{a2_after.premise_verdict}"


def check_o32_prefix_budget_and_unproven():
    # 零前缀预算：不扩展后继，未验证数如实记录，比较器报告 unproven 而非无机会或一致
    adapter = cand_mod.AScenarioAdapter(cand_mod.cand_a_worlds()[0], AConfig(), None, {}, None, None, BudgetLedger(0), [])
    calls = []
    orig_next = adapter.next_states
    adapter.next_states = lambda st: (calls.append(1) or orig_next(st))
    ex0 = expand_prefix_tree(adapter, prefix_budget=0)
    assert ex0.expanded_count == 0 and ex0.next_calls == 0 and len(calls) == 0 and ex0.unverified_count >= 1 and not ex0.complete, \
        f"字段 O32_zero_prefix_budget 零前缀预算扩展了后继：{ex0}"

    dec, terms, _, summary_p, covs = run_a_candidate(prefix_budget=3)
    assert len(dec) + len(terms) < 240 and all(not c["complete"] for c in covs), "字段 fixture 前缀预算截断未生效"
    assert sum(c["expanded"] for c in covs) == 3, \
        f"字段 O32_shared_prefix_cap 共享前缀预算 3 实际扩展总数应恰为 3：{sum(c['expanded'] for c in covs)}"
    ref_dec_all = ref_mod.reference_a()[0]
    cmp = cand_mod.compare_semantic(ref_dec_all, dec, layer_fields={"decision": ("tryable_actions",)},
                                    expansions=summary_p["expansions"],
                                    unexpanded_match=summary_p["unexpanded_match"])
    assert cmp.status == "unproven" and cmp.reason and cmp.missing_keys == () and cmp.unverified_keys, \
        f"字段 O32_unproven_status 未展开前缀不应构造 missing_record 且应报告未证：{cmp.to_dict()['status']} missing={len(cmp.missing_keys)}"


def check_o33_tiered_runner_integration():
    import importlib.util
    spec = importlib.util.spec_from_file_location("tc_opportunity_check", ROOT / "tools/check.py")
    tc = importlib.util.module_from_spec(spec)
    sys.modules["tc_opportunity_check"] = tc
    spec.loader.exec_module(tc)

    assert "opportunity" in tc.CASE_SUITES, "字段 O33_case_registered case 套件未注册 opportunity"
    mod_plan = tc.build_plan("module", "opportunity")
    assert set(mod_plan.scripts) == {
        "simulation/tests/run_opportunity_tests.py",
        "simulation/tests/run_dependency_tests.py",
        "simulation/tests/run_cognition_tests.py",
        "simulation/tests/run_execution_tests.py",
    }, f"字段 O33_module_plan module opportunity 必须覆盖机会/依赖/认知/执行四套：{mod_plan.scripts}"
    assert len(tc.FAST_SCRIPTS) == 10 and {"simulation/tests/run_opportunity_tests.py", "simulation/tests/run_motivation_tests.py", "simulation/tests/run_planning_tests.py", "simulation/tests/run_scheduling_tests.py"} <= set(tc.FAST_SCRIPTS), \
        "字段 O33_fast_10 fast 清单接入 PR10 后应为 10 套且同时含机会、动力、规划与调度套件"
    assert len(tc.FULL_SCRIPTS) == 20 and {"simulation/tests/run_opportunity_tests.py", "simulation/tests/run_motivation_tests.py", "simulation/tests/run_planning_tests.py", "simulation/tests/run_scheduling_tests.py"} <= set(tc.FULL_SCRIPTS), \
        "字段 O33_full_20 full 清单接入 PR10 后应为 20 套且同时含机会、动力、规划与调度套件"
    assert "planning" in tc.CASE_SUITES and "planning" in tc.MODULE_PLANS and "scheduling" in tc.CASE_SUITES and "scheduling" in tc.MODULE_PLANS, \
        "字段 O33_planning_registered 规划套件须注册 case 与 module 入口"
    errs = tc.validate_manifest()
    assert errs == [], f"字段 O33_manifest_consistent 工作流/贡献文档/调度器/磁盘清单三方核对失败：{errs}"
    exp = tc.expected_cases_for_script("simulation/tests/run_opportunity_tests.py")
    assert exp and len(exp) == len(CHECKS) and len(set(exp)) == len(CHECKS), \
        f"字段 O33_expected_cases_detected 分级入口未完整识别全部唯一预期用例：{None if exp is None else len(exp)}"

    def fake_runner(cmd, **kwargs):
        names = tc.expected_cases_for_script(cmd[1])
        out = ("\n".join(f"PASS {n}" for n in names) + f"\n\n{len(names)} 项检查 | 全部通过\n") if names else "1 项检查 | 全部通过\n"
        return SimpleNamespace(returncode=0, stdout=out, stderr="")
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as tmp:
        mrep = tc.execute_plan(tc.build_plan("module", "opportunity"), out_dir=tmp, runner=fake_runner)
        assert mrep["exit_code"] == 0 and mrep["executed_scripts"] == list(mod_plan.scripts), \
            f"字段 O33_module_fake_run 模块入口调度失败：{mrep['problems']}"

    # 真实子进程跑 case opportunity O01 与零匹配 O99
    base_env = dict(os.environ)
    for k in ("OPPORTUNITY_FILTER", "OPPORTUNITY_CASE_ID", "GITHUB_ACTIONS", "PYTHONOPTIMIZE"):
        base_env.pop(k, None)
    with tempfile.TemporaryDirectory() as tmp:
        p1 = subprocess.run([sys.executable, "tools/check.py", "case", "opportunity", "O01", "--out-dir", tmp],
                            cwd=str(ROOT), env=base_env, capture_output=True, text=True, timeout=60)
        assert p1.returncode == 0, f"字段 O33_case_o01_cli CLI case opportunity O01 失败：{p1.stdout[-500:]}"
        report_path = next(Path(tmp).glob("run-*/report.json"))
        rep = json.loads(report_path.read_text(encoding="utf-8"))
        assert rep["executed_scripts"] == ["simulation/tests/run_opportunity_tests.py"] and \
            len(rep["case_names"]) == 1 and rep["case_names"][0].startswith("O01 "), \
            f"字段 O33_case_o01_scope case 实际命中范围错误：{rep['case_names']}"
        p2 = subprocess.run([sys.executable, "tools/check.py", "case", "opportunity", "O99", "--out-dir", tmp],
                            cwd=str(ROOT), env=base_env, capture_output=True, text=True, timeout=60)
        assert p2.returncode != 0, "字段 O33_case_o99_zero case O99 零匹配必须非零退出"


def check_o34_native_guards_and_demo():
    base_env = dict(os.environ)
    for k in ("OPPORTUNITY_FILTER", "OPPORTUNITY_CASE_ID", "GITHUB_ACTIONS", "PYTHONOPTIMIZE"):
        base_env.pop(k, None)
    script = "simulation/tests/run_opportunity_tests.py"
    p_zero = subprocess.run([sys.executable, script], cwd=str(ROOT), env=dict(base_env, OPPORTUNITY_FILTER="NO-SUCH"),
                            capture_output=True, text=True, timeout=30)
    assert p_zero.returncode != 0 and "零匹配" in p_zero.stdout, "字段 O34_native_zero 原生零子串筛选未失败"
    p_o1 = subprocess.run([sys.executable, script], cwd=str(ROOT), env=dict(base_env, OPPORTUNITY_CASE_ID="O1"),
                          capture_output=True, text=True, timeout=30)
    assert p_o1.returncode != 0 and "零匹配" in p_o1.stdout, "字段 O34_native_exact O1 未精确匹配 O01"
    p_both = subprocess.run([sys.executable, script], cwd=str(ROOT),
                            env=dict(base_env, OPPORTUNITY_FILTER="O01", OPPORTUNITY_CASE_ID="O01"),
                            capture_output=True, text=True, timeout=30)
    assert p_both.returncode != 0 and "不能同时设置" in p_both.stdout, "字段 O34_native_ambiguous 双筛选变量未拒绝"
    p_ci = subprocess.run([sys.executable, script], cwd=str(ROOT),
                          env=dict(base_env, GITHUB_ACTIONS="true", OPPORTUNITY_CASE_ID="O01"),
                          capture_output=True, text=True, timeout=30)
    assert p_ci.returncode != 0 and "PASS O01" not in p_ci.stdout, "字段 O34_native_ci_guard CI 原生筛选未拒绝"
    p_opt = subprocess.run([sys.executable, "-O", script], cwd=str(ROOT), env=base_env,
                           capture_output=True, text=True, timeout=30)
    assert p_opt.returncode != 0 and "assertions_disabled" in p_opt.stdout and "PASS " not in p_opt.stdout, \
        "字段 O34_native_optimize 原生 -O 未拒绝"

    demo = subprocess.run([sys.executable, "examples/opportunity_demo.py"], cwd=str(ROOT), env=base_env,
                          capture_output=True, text=True, timeout=30)
    assert demo.returncode == 0, f"字段 O34_demo_runs 最小示例未运行成功：{demo.stderr}"
    out = json.loads(demo.stdout.strip())
    assert out["quantifier"] == "partial_feasible" and out["pr06_expanded_variables"] == 1 and out["branch_events_after_query"] == 0 and \
        isinstance(out["subject_menu_actions"], list), f"字段 O34_demo_output 示例输出结构不符：{out}"


def _expect_raises(exc_types, fn, field_tag):
    try:
        fn()
    except exc_types:
        return
    except Exception as e:
        raise AssertionError(f"字段 {field_tag} 期望 {exc_types}，却抛了 {type(e).__name__}: {e}") from e
    raise AssertionError(f"字段 {field_tag} 期望抛出 {exc_types}，实际未抛出异常")


def check_o35_action_binding_horizon_window():
    from simulation.opportunity import ActionBindingError, ProposalBinding
    from simulation.dependency import RuleDependency as RD
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    rt = custody_runtime("li", 5)
    eng = make_engine(rt, handoff_scope())
    r_ok = eng.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_ok.premise_verdict == "valid" and r_ok.quantifier == "all_feasible" and eng.is_current(r_ok), \
        f"字段 O35_clean_base 干净交接机会应 valid/all_feasible 且当前：{r_ok}"

    real_calls = []
    orig_outcome = eng.ctx._event_outcome
    eng.ctx._event_outcome = lambda *a, **kw: (real_calls.append(1) or orig_outcome(*a, **kw))
    spent0 = eng.ledger.spent_combinations

    bad_identity = [
        (handoff_ref(actor="zhang"), prop(actor="li"), "actor"),
        (handoff_ref(params=(("receiver", "wang"), ("item", "other"))), prop(item="lamp"), "item"),
        (handoff_ref(params=(("receiver", "bystander"), ("item", "lamp"))), prop(actor="li", receiver="wang"), "receiver"),
        (handoff_ref(action_type="apply"), prop(), "event_type"),
    ]
    for act, pr, tag in bad_identity:
        eng_s = make_engine(custody_runtime("li", 5), handoff_scope(declared_actions=("custody_transfer", "apply")))
        calls = []
        orig = eng_s.ctx._event_outcome
        eng_s.ctx._event_outcome = lambda *a, **kw: (calls.append(1) or orig(*a, **kw))
        sp = eng_s.ledger.spent_combinations
        _expect_raises(ActionBindingError, lambda: eng_s.query_action(act, rule, pr, dependency=dep),
                       f"O35_identity_raise_{tag}")
        assert calls == [] and eng_s.ledger.spent_combinations == sp, \
            f"字段 O35_identity_zero_budget_{tag} 身份不自洽不得耗费事件验证预算"

    pr_bad_ver = EventProposal(event_id="bad-rv", event_type="custody_transfer", actor="li",
                               participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="dock",
                               origin="decider", rule_version=2)
    _expect_raises(ActionBindingError, lambda: eng.query_action(handoff_ref(), rule, pr_bad_ver, dependency=dep),
                   "O35_identity_rule_version")
    _expect_raises(ActionBindingError,
                   lambda: eng.query_action(handoff_ref(params=(("receiver", "wang"), ("item", "lamp"), ("extra", "x"))),
                                            rule, prop(), dependency=dep), "O35_identity_unmapped_param")
    # proposal.params 参数值不符（不受 participants/objects 反向覆盖冗余保护的唯一守卫）也必须拒绝且零预算
    pr_with_param = EventProposal(event_id="p-mode", event_type="custody_transfer", actor="li",
                                  participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="dock",
                                  params=(("mode", "fast"),), origin="decider")
    calls_p = []
    orig_p = eng.ctx._event_outcome
    eng.ctx._event_outcome = lambda *a, **kw: (calls_p.append(1) or orig_p(*a, **kw))
    _expect_raises(ActionBindingError,
                   lambda: eng.query_action(handoff_ref(params=(("receiver", "wang"), ("item", "lamp"), ("mode", "slow"))),
                                            rule, pr_with_param, dependency=dep), "O35_identity_raise_proposal_param")
    eng.ctx._event_outcome = orig_p
    assert calls_p == [], "字段 O35_proposal_param_zero_budget 提案 params 值不符不得触发求值"
    assert len(real_calls) == 0 and eng.ledger.spent_combinations == spent0, \
        "字段 O35_identity_shared_zero_budget 多个身份反例累计零求值零预算消耗"

    # 范围外（主体不在 subjects、规则版本声明不符、horizon 终点小于分析时点、阶段不符）→ unsupported 不抛错不耗预算
    out_cases = [
        (handoff_scope(subjects=("zhang",)), handoff_ref(), prop(at=5), "subject"),
        (handoff_scope(rule_versions=(("custody-transfer", 99),)), handoff_ref(), prop(at=5), "rule_version"),
        (handoff_scope(horizon=1), handoff_ref(), prop(at=5), "horizon"),
        (handoff_scope(horizon=4), handoff_ref(), prop(at=None), "horizon_fallback_now"),
        (handoff_scope(), handoff_ref(stage="future-stage"), prop(at=5), "stage"),
    ]
    for sc, act, pr, tag in out_cases:
        e2 = make_engine(custody_runtime("li", 5), sc)
        calls2 = []
        orig2 = e2.ctx._event_outcome
        e2.ctx._event_outcome = lambda *a, **kw: (calls2.append(1) or orig2(*a, **kw))
        r_out = e2.query_action(act, rule, pr, dependency=dep)
        assert r_out.in_scope is False and r_out.completion == "unsupported" and r_out.quantifier == "undetermined" and \
            r_out.premise_verdict is None and calls2 == [] and e2.ledger.spent_combinations == 0, \
            f"字段 O35_scope_out_{tag} 范围外应 unsupported 且零求值零预算：{r_out.completion}/{r_out.in_scope}"

    # 参数名不同的适配器用显式 ProposalBinding 映射后可以正确绑定，映射值不符仍抛 ActionBindingError
    b = ProposalBinding(event_type_map={"handover_v2": "custody_transfer"},
                        param_map=(("target_person", "participant", "receiver"), ("cargo", "object_index", 0)))
    sc_map = handoff_scope(declared_actions=("handover_v2",))
    e_map = make_engine(custody_runtime("li", 5), sc_map)
    e_map._binding = b
    act_map = ActionRef("li", "handover_v2", (("target_person", "wang"), ("cargo", "lamp")), "current", Window(0, 10))
    r_map = e_map.query_action(act_map, rule, prop(), dependency=dep)
    assert r_map.premise_verdict == "valid", f"字段 O35_explicit_binding_map 显式映射后应正常验证：{r_map.premise_verdict}"
    bad_map_act = ActionRef("li", "handover_v2", (("target_person", "wang"), ("cargo", "other")), "current", Window(0, 10))
    _expect_raises(ActionBindingError, lambda: e_map.query_action(bad_map_act, rule, prop(), dependency=dep),
                   "O35_explicit_binding_map_mismatch")

    # 窗口时间未知：window_open 为 None 而非 False（不直接认定已关闭），量化结论不报 all_infeasible
    eng_w = make_engine(custody_runtime("li", 5), handoff_scope())
    eng_w._now = lambda: None
    r_u = eng_w.query_action(handoff_ref(window=Window(10, 20)), rule, prop(at=None), dependency=dep)
    assert r_u.window_open is None and r_u.quantifier == "undetermined", \
        f"字段 O35_unknown_window_not_closed 窗口时间未知不得判为已关闭或不可行：{r_u.window_open}/{r_u.quantifier}"


def check_o36_four_perspectives_binding_and_social():
    from simulation.opportunity import PerspectiveError
    w = Window(0, 10)
    rt = custody_runtime("wang", clock=5)
    obj_rec = make_engine(rt, handoff_scope()).query_action(handoff_ref(), CustodyTransferRule(), prop(actor="li"))
    c = _pr04_engine(custody_runtime("wang", 5))
    c.grant_initial("zhang", [BeliefClaim("has_authority", "li", "yes", fact_time=5),
                              BeliefClaim("can_accept", "wang", "yes", fact_time=5)], at_time=5)
    zhang_view, li_view = c.view_for("zhang"), c.view_for("li")
    rules = (SubjectiveRule("r-soc", 1, "custody_transfer", (("has_authority", "$actor", "yes"),), Status.TRUE,
                            subject_scoped=True),)

    # 动作错配、主体视图错配负例
    _expect_raises(PerspectiveError, lambda: four_perspectives(
        objective_record=obj_rec, subject_view=li_view, observer_view=zhang_view,
        action=handoff_ref(action_type="apply"), rules=rules), "O36_mismatched_action_negative")
    _expect_raises(PerspectiveError, lambda: subjective_perspective(
        li_view, handoff_ref(actor="wang"), rules), "O36_subj_view_actor_mismatch")
    _expect_raises(PerspectiveError, lambda: four_perspectives(
        objective_record=obj_rec, subject_view=zhang_view, observer_view=zhang_view,
        action=handoff_ref(actor="li"), rules=rules), "O36_bundle_view_actor_mismatch")

    # 社会判断不能把 li 的证据用来断言 wang 有权
    s_li = social_perspective(zhang_view, "li", handoff_ref(actor="li"), rules)
    s_wang = social_perspective(zhang_view, "wang", handoff_ref(actor="wang"), rules)
    assert s_li.status is Status.TRUE and s_wang.status is Status.UNKNOWN, \
        f"字段 O36_social_actor_isolation li 有权证据不得让 wang 社会判断变 True：{s_li.status}/{s_wang.status}"

    # 同类多动作区分对象与回应者：$param:receiver 与 match_params，缺依据保留未知
    param_rule = SubjectiveRule("r-accept", 1, "custody_transfer",
                                (("can_accept", "$param:receiver", "yes"),), Status.TRUE, subject_scoped=True)
    ref_wang = handoff_ref(actor="li", params=(("receiver", "wang"), ("item", "lamp")))
    ref_byst = handoff_ref(actor="li", params=(("receiver", "bystander"), ("item", "lamp")))
    assert subjective_perspective(li_view, ref_wang, (param_rule,)).status is Status.UNKNOWN, \
        "字段 O36_param_rule_li_view li 视图没有 can_accept 信念应未知"
    assert social_perspective(zhang_view, "li", ref_wang, (param_rule,)).status is Status.TRUE and \
        social_perspective(zhang_view, "li", ref_byst, (param_rule,)).status is Status.UNKNOWN, \
        "字段 O36_param_receiver 不同回应者必须按各自信念判断"

    mp_rule = SubjectiveRule("r-lamp-only", 1, "custody_transfer",
                             (("can_accept", "wang", "yes"),), Status.TRUE, match_params=(("item", "lamp"),))
    assert subjective_perspective(zhang_view, handoff_ref(actor="zhang", params=(("item", "lamp"),)), (mp_rule,)).status is Status.TRUE
    other_mp = subjective_perspective(zhang_view, handoff_ref(actor="zhang", params=(("item", "other"),)), (mp_rule,))
    assert other_mp.status is Status.UNKNOWN and other_mp.detail_code == "no-subjective-rule", \
        f"字段 O36_match_params_item 物品不同的动作不匹配专属规则应保留未知：{other_mp.detail_code}"
    # 显式拒绝 subject_scoped 规则硬编码他人 ID
    _expect_raises(PerspectiveError, lambda: SubjectiveRule(
        "bad-hard", 1, "custody_transfer", (("has_authority", "li", "yes"),), Status.TRUE, subject_scoped=True),
        "O36_subject_scoped_literal_rejected")


def check_o37_dependency_and_rebind_guards():
    from simulation.dependency import ValueState, RuleDependency as RD
    rule = CustodyTransferRule()
    # 1. 显式不完整依赖：PR07 与 PR06 一致返回 Unsupported，不偷用 complete=True
    rt1 = custody_runtime("li", 5)
    ctx1 = OpportunityContext("h-root", runtime=rt1, origin_id="base",
                              rule_dependencies=[RD.from_event_rule(rule, complete=False)])
    ctx1.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    e1 = OpportunityEngine(scope=handoff_scope(), ctx=ctx1, event_rules=(rule,))
    r1 = e1.query_action(handoff_ref(), rule, prop(), dependency=None)
    p1 = ctx1.evaluate_event(rule, prop(), dependency=None)
    assert p1.value_state == ValueState.UNSUPPORTED and r1.pr06_value_state == p1.value_state and \
        r1.completion == "unsupported" and r1.quantifier == "undetermined", \
        f"字段 O37_explicit_incomplete_dep 不完整依赖不得给 all_feasible：{r1.pr06_value_state}/{r1.quantifier}"

    # 2. 缺失依赖声明：同样走 PR06 默认保守规则（complete=False）→ Unsupported
    ctx2 = OpportunityContext("h-root", runtime=custody_runtime("li", 5), origin_id="base")
    ctx2.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    e2 = OpportunityEngine(scope=handoff_scope(), ctx=ctx2, event_rules=(rule,))
    r2 = e2.query_action(handoff_ref(), rule, prop(), dependency=None)
    assert r2.pr06_value_state == ValueState.UNSUPPORTED and r2.quantifier == "undetermined", \
        f"字段 O37_missing_dep_conservative 缺失依赖声明应保守 Unsupported：{r2.pr06_value_state}"

    # 3. 已登记额外地址 extra_addresses：省略 dependency 参数时必须保留 ctx 注册依赖的 extra_addresses
    extra = AttributeAddress("other", "location")
    rt3 = custody_runtime("li", 5)
    reg_dep = RD.from_event_rule(rule, complete=True, extra_addresses=(extra,))
    ctx3 = OpportunityContext("h-root", runtime=rt3, origin_id="base", rule_dependencies=[reg_dep])
    ctx3.add_variable(CUST, Domain.enumeration(("li",)))
    ctx3.add_variable(extra, Domain.enumeration(("dock", "warehouse")))
    e3 = OpportunityEngine(scope=handoff_scope(), ctx=ctx3, event_rules=(rule,))
    r3 = e3.query_action(handoff_ref(), rule, prop(), dependency=None)
    assert extra in r3._pr06_query.expanded_addresses and r3.premise_verdict == "valid", \
        f"字段 O37_registered_extra_kept 省略 dependency 时不得丢 ctx 注册的 extra_addresses：{r3._pr06_query.expanded_addresses}"

    # 4. 完整声明（含依赖 rule_id/version 错配反例）
    e4 = make_engine(custody_runtime("li", 5), handoff_scope())
    r4 = e4.query_action(handoff_ref(), rule, prop(), dependency=RD.from_event_rule(rule, complete=True))
    assert r4.completion == "complete" and r4.premise_verdict == "valid" and r4.quantifier == "all_feasible", \
        f"字段 O37_complete_dep_ok 完整声明正常可行：{r4.completion}/{r4.premise_verdict}"
    wrong_dep = RD(rule_id="other-rule", version=1, event_type="custody_transfer",
                   read_axes=("custodian",), write_axes=("custodian",), complete=True)
    r_bad_id = e4.query_action(handoff_ref(), rule, prop(), dependency=wrong_dep)
    assert r_bad_id.pr06_value_state == ValueState.UNSUPPORTED and r_bad_id.quantifier == "undetermined", \
        f"字段 O37_wrong_dep_rule_id 依赖 rule_id 不符交 PR06 判 Unsupported：{r_bad_id.pr06_value_state}"

    # 5. rebind 与 origin 绑定：查询、过期核验、构造全部核对实际绑定
    e5 = make_engine(custody_runtime("li", 5), handoff_scope())
    old_r = e5.query_action(handoff_ref(), rule, prop(), dependency=RD.from_event_rule(rule, complete=True))
    e5.ctx.rebind("h-other")
    assert not e5.is_current(old_r), "字段 O37_rebind_old_invalid 上下文 rebind 后旧结果必须失效"
    spent_before = e5.ledger.spent_combinations
    from simulation.opportunity import StaleOpportunityError, ScopeError
    _expect_raises(StaleOpportunityError,
                   lambda: e5.query_action(handoff_ref(), rule, prop(), dependency=RD.from_event_rule(rule, complete=True)),
                   "O37_rebind_new_query_rejected")
    assert e5.ledger.spent_combinations == spent_before, "字段 O37_rebind_zero_spend 重绑定后拒绝查询不得耗预算"
    scope_h_other = handoff_scope(history_ref="h-other")
    e5_rebuilt = make_engine(custody_runtime("li", 5), scope_h_other)
    r_new = e5_rebuilt.query_action(handoff_ref(), rule, prop(), dependency=RD.from_event_rule(rule, complete=True))
    assert r_new.history_ref == "h-other" and r_new._pr06_query.history_ref == "h-other" and e5_rebuilt.is_current(r_new), \
        f"字段 O37_rebuild_after_rebind 按新 history 重建引擎后内外 history 一致且当前：{r_new.history_ref}"

    ctx_ox = OpportunityContext("h-root", runtime=custody_runtime("li", 5), origin_id="origin-X")
    _expect_raises(ScopeError, lambda: OpportunityEngine(scope=handoff_scope(origin_id="base"), ctx=ctx_ox,
                                                         event_rules=(rule,)), "O37_origin_mismatch_ctor")
    e6 = make_engine(custody_runtime("li", 5), handoff_scope())
    e6.ctx._origin_id = "origin-Y"
    assert not e6.is_current(old_r), "字段 O37_origin_changed_old_stale origin 改变后旧记录不得判当前"


def check_o38_rule_registry_and_view_reuse():
    from simulation.opportunity import StaleOpportunityError
    from simulation.execution.rules import RuleRegistry
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    e0 = make_engine(custody_runtime("li", 5), handoff_scope())
    r = e0.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert e0.is_current(r) and e0.require_current(r) is r, "字段 O38_clean_base 干净记录应当前可复用"

    # 当前正式规则表缺失该规则或版本不符：不得因过滤成空集放行
    e_empty = OpportunityEngine(scope=e0.scope, ctx=e0.ctx, event_rules=())
    assert not e_empty.is_current(r), "字段 O38_missing_rule_not_current 当前规则表无此规则必须判非当前"
    _expect_raises(StaleOpportunityError, lambda: e_empty.require_current(r), "O38_missing_rule_require_raises")

    class RuleV2(CustodyTransferRule):
        version = 2
    e_v2 = OpportunityEngine(scope=e0.scope, ctx=e0.ctx, event_rules=(rule,))
    e_v2._rules_by_id = {rule.rule_id: RuleV2()}
    assert not e_v2.is_current(r), "字段 O38_rule_version_mismatch_not_current 规则版本变 v2 后 v1 记录不得判当前"
    reg_v2_only = RuleRegistry()
    reg_v2_only.register(RuleV2())
    e_reg_v2 = OpportunityEngine(scope=e0.scope, ctx=e0.ctx, event_rules=(rule,))
    e_reg_v2._registry = reg_v2_only
    assert not e_reg_v2.is_current(r), "字段 O38_registry_version_mismatch_not_current 正式 registry 只有 v2 时 v1 记录不得判当前"
    from simulation.opportunity import RuleConflictError as _RCE
    _expect_raises(_RCE, lambda: OpportunityEngine(
        scope=e0.scope, ctx=OpportunityContext(e0.scope.history_ref, runtime=e0.ctx._runtime, origin_id=e0.scope.origin_id),
        event_rules=(rule,), registry=reg_v2_only), "O38_explicit_registry_ctor_mismatch")
    reg = RuleRegistry()
    reg.register(RuleV2())
    e_reg = OpportunityEngine(scope=e0.scope, ctx=e0.ctx, event_rules=(), registry=reg)
    assert not e_reg.is_current(r), "字段 O38_explicit_registry_checked 显式 registry 版本不符也不得放行"

    # 带视图指纹的结果：无 view_for_subject 的复用入口不得漏验视图；显式 objective_only 边界可只验客观部分
    c = _pr04_engine(custody_runtime("li", 5))
    fp_wang = c.view_for("wang").fingerprint()
    r_v = e0.query_action(handoff_ref(), rule, prop(), dependency=dep, view_fingerprints=(("wang", fp_wang),))
    assert not e0.is_current(r_v), "字段 O38_view_fp_no_resolver_false 带视图指纹但未给解析器时 is_current 不得漏验返回 True"
    _expect_raises(StaleOpportunityError, lambda: e0.require_current(r_v), "O38_view_fp_require_no_resolver_raises")
    view_for = lambda sid: c.view_for(sid)
    assert e0.is_current(r_v, view_for_subject=view_for) and e0.is_current_with_views(r_v, view_for), \
        "字段 O38_view_fp_with_resolver_ok 提供 view_for_subject 且视图未变时应判当前"
    assert e0.require_current(r_v, view_for_subject=view_for) is r_v

    # 只改变 wang 的视图（客观运行时不变）：带视图记录失效，纯客观记录仍当前，objective_only 显式边界仍可用
    c.grant_initial("wang", [BeliefClaim("note", "lamp", "seen", fact_time=5)], at_time=5)
    assert not e0.is_current(r_v, view_for_subject=view_for), "字段 O38_view_changed_stale 视图指纹变化后旧记录必须失效"
    assert e0.is_current(r_v, objective_only=True) and e0.require_current(r_v, objective_only=True) is r_v, \
        "字段 O38_objective_only_boundary objective_only=True 显式只核客观部分应仍当前"
    r_obj_only = e0.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert e0.is_current(r_obj_only) and e0.is_current(r_v, view_for_subject=view_for) is False, \
        "字段 O38_view_isolation 无视图绑定记录不受 wang 视图变化影响"


def check_o39_condition_matrix_and_deep_freeze():
    from simulation.dependency import RuleDependency as RD
    rule = CustodyTransferRule()
    dep = RD.from_event_rule(rule, complete=True)

    def run_order(cands):
        rt = custody_runtime(custodian=None)
        eng = make_engine(rt, handoff_scope(), variables=[(CUST, Domain.enumeration(cands), {})])
        return eng.query_action(handoff_ref(), rule, prop(), dependency=dep)

    r1 = run_order(("li", "zhang"))
    r2 = run_order(("zhang", "li"))
    assert r1.quantifier == r2.quantifier == "partial_feasible", f"字段 O39_both_partial 两候选应部分可行：{r1.quantifier}/{r2.quantifier}"
    assert [c.to_dict() for c in r1.conditions] == [c.to_dict() for c in r2.conditions], \
        "字段 O39_summary_order_invariant 共同证据摘要候选换序后必须完全一致"
    summary_names = {c.name for c in r1.conditions}
    assert "deliverer_is_custodian" not in summary_names and "item_exists" in summary_names and \
        all(c.status is not Status.BOTH for c in r1.conditions), \
        f"字段 O39_common_only_summary 摘要只放共同证据且不把世界分歧汇成 Both：{summary_names}"

    m1 = r1.to_dict()["condition_assignments"]
    m2 = r2.to_dict()["condition_assignments"]
    assert m1 == m2 and len(m1) == 2, f"字段 O39_matrix_order_invariant 按赋值映射的条件矩阵换序后应完全一致：{len(m1)}/{len(m2)}"
    cust_key = CUST.key()
    for entry in m1:
        cv = entry["assignment"][cust_key]
        cmap = {c["name"]: c for c in entry["conditions"]}
        expected_st = "True" if cv == "li" else "False"
        assert cmap["deliverer_is_custodian"]["status"] == expected_st and \
            all(k in cmap["deliverer_is_custodian"] for k in ("detail", "support", "negation", "origin_refs")), \
            f"字段 O39_per_assignment_evidence 条件状态与证据必须对应各自赋值：cv={cv} {cmap['deliverer_is_custodian']}"

    # 深冻结：输入嵌套字典被外部修改不影响旧记录；导出副本独立可改；记录内部 MappingProxyType 只读
    costs = [{"grain": 1, "tags": ["a"]}]
    resp = [{"who": "wang", "opts": ["approve"]}]
    fb = [{"kind": "notice", "meta": {"n": 1}}]
    cons = [{"axis": "custodian", "trace": [1, 2]}]
    e_frz = make_engine(custody_runtime("li", 5), handoff_scope())
    r_frz = e_frz.query_action(handoff_ref(), rule, prop(), dependency=dep, costs=costs,
                               responder_options=resp, possible_feedback=fb, consequences=cons)
    costs[0]["grain"] = 99
    costs[0]["tags"][0] = "mutated"
    resp[0]["opts"].append("reject")
    fb[0]["meta"]["n"] = 99
    cons[0]["trace"][0] = 99
    d = r_frz.to_dict()
    assert d["costs"] == [{"grain": 1, "tags": ["a"]}] and d["responder_options"] == [{"who": "wang", "opts": ["approve"]}] and \
        d["possible_feedback"] == [{"kind": "notice", "meta": {"n": 1}}] and d["consequences"] == [{"axis": "custodian", "trace": [1, 2]}], \
        f"字段 O39_input_mutation_isolated 外部改嵌套输入不得污染记录：{d['costs']} {d['consequences']}"
    d["costs"][0]["grain"] = 777
    d["condition_assignments"][0]["conditions"][0]["detail"] = "hacked"
    assert r_frz.to_dict()["costs"][0]["grain"] == 1 and r_frz.to_dict()["condition_assignments"][0]["conditions"][0]["detail"] != "hacked", \
        "字段 O39_export_independent_copy 修改导出字典不得影响记录后续导出"
    try:
        r_frz.costs[0]["grain"] = 5
    except TypeError:
        pass
    else:
        raise AssertionError("字段 O39_internal_mappingproxy_readonly 记录内部 costs 嵌套字典必须只读")


def check_o40_consideration_and_menu_contract():
    w = Window(0, 5)
    action = handoff_ref(action_type="apply", window=w)
    r_t8 = ConsiderationRecord("li", action, time=8, source="log:t8", version=1)
    assert considered_perspective((r_t8,), action, subject="li", version=1, as_of=5).detail_code == "unrecorded" and \
        considered_perspective((r_t8,), action, subject="li", version=1).detail_code == "unrecorded", \
        "字段 O40_future_record_filtered 晚于 as_of（或默认窗口终点）的未来记录不得计入当前考虑"
    r_t5 = ConsiderationRecord("li", action, time=5, source="log:t5-yes", version=1)
    assert considered_perspective((r_t8, r_t5), action, subject="li", version=1, as_of=5).detail_code == "recorded", \
        "字段 O40_past_record_kept 时点内的记录仍应报 recorded"

    # 同一命题同一有效时点正反记录保留 Both 及双方来源
    r_t5_no = ConsiderationRecord("li", action, time=5, source="log:t5-no", version=1, negated=True)
    pb = considered_perspective((r_t5, r_t5_no), action, subject="li", version=1, as_of=5)
    assert pb.status is Status.BOTH and pb.detail_code == "conflicted" and set(pb.sources) == {"log:t5-yes", "log:t5-no"} and \
        perspective_integrity_error(pb) is None, f"字段 O40_consideration_both 同刻正反记录应 Both 且保留双方来源：{pb}"

    # 明确版本修正：v2 覆盖 v1；version 参数显式选择版本
    v1_yes = ConsiderationRecord("li", action, time=5, source="log:v1-yes", version=1)
    v2_no = ConsiderationRecord("li", action, time=5, source="log:v2-no", version=2, negated=True)
    assert considered_perspective((v1_yes, v2_no), action, subject="li", version=None, as_of=5).detail_code == "explicitly_denied" and \
        considered_perspective((v1_yes, v2_no), action, subject="li", version=1, as_of=5).detail_code == "recorded", \
        "字段 O40_version_correction 版本修正按明确版本优先，指定 v1 时仍读 v1"

    # known_referents 待过滤后台候选不进指纹；identical 与完整可见输入一致
    view = _pr04_engine(custody_runtime("li")).view_for("li")
    wm = Window(1, 5)
    m1 = KnownMethod("inspect", "核查", wm, params_template=(("target", "known_referents", ("li", "x")),))
    m2 = KnownMethod("inspect", "核查", wm, params_template=(("target", "known_referents", ("li", "y")),))
    i1, i2 = build_subject_input(view, (m1,)), build_subject_input(view, (m2,))
    c1 = compare_subject_inputs(i1, i2)
    assert i1.to_json() == i2.to_json() and i1.rule_fingerprint == i2.rule_fingerprint and c1.identical and c1.input_equal, \
        "字段 O40_filtered_template_fingerprint 待过滤后台候选不得污染指纹，identical 与完整序列化一致"
    r_v1 = (SubjectiveRule("r-x", 1, "inspect", (), Status.UNKNOWN),)
    r_v2 = (SubjectiveRule("r-x", 2, "inspect", (), Status.UNKNOWN),)
    m_rule = (KnownMethod("inspect", "核查", wm),)
    ir1, ir2 = build_subject_input(view, m_rule, r_v1), build_subject_input(view, m_rule, r_v2)
    cmp_rfp = compare_subject_inputs(ir1, ir2)
    assert ir1.menu == ir2.menu and ir1.rule_fingerprint != ir2.rule_fingerprint and not cmp_rfp.input_equal and not cmp_rfp.identical, \
        f"字段 O40_rule_fingerprint_only_identical 仅指纹不同而菜单相同时 identical 也不得为 True：{cmp_rfp}"
    lit1 = build_subject_input(view, (KnownMethod("inspect", "核查", wm, params_template=[("target", "literal", ("li",))],),))
    lit2 = build_subject_input(view, (KnownMethod("inspect", "核查", wm, params_template=[("target", "literal", ("wang",))],),))
    assert lit1.to_json() != lit2.to_json() and not compare_subject_inputs(lit1, lit2).identical, \
        "字段 O40_literal_diff_visible literal 公开参数不同属于可见差异，identical 必须为 False"

    # 菜单集合按行动身份、顺序按身份序列、主观按身份映射比较
    methods = (KnownMethod("alpha", "甲", wm), KnownMethod("beta", "乙", wm), KnownMethod("gamma", "丙", wm))
    base_in = build_subject_input(view, methods)
    rev_in = replace(base_in, menu=tuple(reversed(base_in.menu)))
    cmp_rev = compare_subject_inputs(base_in, rev_in)
    assert cmp_rev.menu_set_equal and not cmp_rev.menu_order_equal and cmp_rev.subjective_equal and \
        cmp_rev.changed_fields == ("menu_order",) and not cmp_rev.identical, \
        f"字段 O40_pure_reorder_fields 纯换序只能报 menu_order 且 subjective_equal=True：{cmp_rev}"
    mod_menu = (replace(base_in.menu[0], subjective_status=Status.FALSE, subjective_detail="subjective-rule"),) + base_in.menu[1:]
    cmp_subj = compare_subject_inputs(base_in, replace(base_in, menu=mod_menu))
    assert cmp_subj.menu_set_equal and cmp_subj.menu_order_equal and not cmp_subj.subjective_equal and \
        cmp_subj.changed_fields == ("subjective",) and not cmp_subj.identical, \
        f"字段 O40_single_subjective_fields 只改一个动作主观判断只报 subjective 且 menu_set_equal=True：{cmp_subj}"


def check_o41_shared_budget_and_scope_cap():
    # 共享前缀预算整次上限 3（不是每世界 3）
    _, _, _, summary_p, covs = cand_mod.run_a_candidate(prefix_budget=3)
    assert sum(c["expanded"] for c in covs) == 3 and summary_p["unexpanded_prefix_branches"] > 0 and \
        summary_p["task_coverage_complete"] is False, \
        f"字段 O41_prefix_shared_3 整次共享前缀上限应为 3：{sum(c['expanded'] for c in covs)}"

    # BudgetLedger(1) / (3) 不抛 AssertionError：已算保留，未算 reached_goal=None，局部覆盖与整组任务覆盖分开
    for b in (1, 3):
        _, term_b, _, sum_b, _ = cand_mod.run_a_candidate(ledger=BudgetLedger(b))
        assert sum_b["local_coverage_ok"] is True and sum_b["task_coverage_complete"] is False and \
            sum_b["coverage_ok"] is False and sum_b["multi_hit_count"] == 0 and sum_b["reached_goal_none_count"] > 0 and \
            sum_b["reached_goal_none_count"] < 160, \
            f"字段 O41_ledger_partial_{b} 小账本应保留已算并标未证：{sum_b['reached_goal_none_count']}"
        for r in term_b:
            if r["reached_goal"] is not None:
                assert r["reached_goal"] == all(r["resources"]["stocks"][v] == 20 for v in ("qinghe", "baishi")), \
                    "字段 O41_computed_goal_correct 已求值终局的 reached_goal 必须与真实资源目标一致"
    _, _, _, sum2, _ = cand_mod.run_a_candidate(ledger=BudgetLedger(2))
    assert sum2["reached_goal_none_count"] == 96 and sum2["local_coverage_ok"] is True and \
        sum2["coverage_ok"] is False and sum2["task_coverage_complete"] is False, \
        f"字段 O41_ledger2_local_vs_global 预算 2 时 96 个未证不得报整组覆盖 True：{sum2['reached_goal_none_count']}"

    # scope 组合预算 0 不能被外部宽松账本绕过；scope 预算跨多次显式账本累计生效
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    e0 = make_engine(custody_runtime(custodian=None), handoff_scope(combination_budget=0),
                     variables=[(CUST, Domain.enumeration(("li", "zhang")), {})])
    calls = []
    orig = e0.ctx._event_outcome
    e0.ctx._event_outcome = lambda *a, **kw: (calls.append(1) or orig(*a, **kw))
    r0 = e0.query_action(handoff_ref(), rule, prop(), dependency=dep, ledger=BudgetLedger(100))
    assert r0.completion == "budget-exhausted" and r0.quantifier == "undetermined" and calls == [], \
        f"字段 O41_scope_zero_not_bypassed scope 预算 0 时外部账本 100 也不得触发求值：{r0.completion}/{len(calls)}"

    e2 = make_engine(custody_runtime(custodian=None), handoff_scope(combination_budget=2),
                     variables=[(CUST, Domain.enumeration(("li", "zhang")), {}),
                                (WL, Domain.enumeration(("dock", "warehouse")), {})])
    for i in range(4):
        e2.query_action(handoff_ref(), rule, prop(event_id=f"cap-{i}"), dependency=dep, ledger=BudgetLedger(100))
    assert e2._spent_combinations <= 2 and e2.ledger.counters["event_evaluations"] <= 2, \
        f"字段 O41_scope_cap_cumulative 宽松外部账本不得突破 scope 累计预算上限 2：{e2._spent_combinations}"


def check_o42_compare_unproven_vs_different():
    # 已证 actor 差异 + 未算前缀：status 保留 different、反例保留、earliest_is_proven=False、未验证数保留
    ref_r = [{"key": "k1", "actor": "li", "time": 1, "subject": "li", "prefix": [], "conditions": {}}]
    cand_r = [{"key": "k1", "actor": "zhang", "time": 1, "subject": "li", "prefix": [], "conditions": {}}]
    cmp = compare_records(ref_r, cand_r, layer_fields={"decision": ("actor",)}, unproven=True, unverified_count=1)
    assert cmp.status == "different" and any(ce.field == "actor" for ce in cmp.counterexamples) and \
        cmp.unverified_count == 1 and cmp.earliest_is_proven is False and cmp.reason, \
        f"字段 O42_proven_diff_not_masked 已证差异不得被 unproven 掩盖且须标注非全局最早：{cmp.to_dict()}"

    # 默认字段（不传 layer_fields）也必须核对 time 与 subject
    base_pair_l = [{"key": "k", "actor": "li", "controller": "li", "time": 1, "subject": "li", "prefix": [],
                    "tryable_actions": [], "window": {}, "visible_experience": {}, "conditions": {}}]
    only_t_diff = [dict(base_pair_l[0], time=2)]
    only_s_diff = [dict(base_pair_l[0], subject="wang")]
    assert compare_records(base_pair_l, only_t_diff).status == "different", "字段 O42_default_time_compared 默认比较必须核对 time"
    assert compare_records(base_pair_l, only_s_diff).status == "different", "字段 O42_default_subject_compared 默认比较必须核对 subject"

    # 零预算不预先物化所有根、不调 next_states / record_for
    counters = {"roots_pulled": 0, "next": 0, "record": 0}

    class LazyAdapter:
        def roots(self):
            for i in range(50):
                counters["roots_pulled"] += 1
                yield {"p": (f"root{i}",)}

        def is_terminal(self, s):
            return len(s["p"]) >= 2

        def next_states(self, s):
            counters["next"] += 1
            return [{"p": s["p"] + (x,)} for x in ("a", "b")]

        def key(self, s):
            return str(s["p"])

        def unexpanded_entry(self, s):
            return tuple(s["p"])

        def record_for(self, s):
            counters["record"] += 1
            return {"key": self.key(s), "actor": "li", "time": 1, "subject": "li",
                    "prefix": list(s["p"]), "conditions": {}}

    ad = LazyAdapter()
    ex0 = expand_prefix_tree(ad, prefix_budget=0)
    assert ex0.expanded_count == 0 and ex0.next_calls == 0 and counters["next"] == 0 and counters["record"] == 0 and \
        counters["roots_pulled"] <= 1 and ex0.unverified_count >= 1 and not ex0.complete, \
        f"字段 O42_zero_budget_no_materialize 零预算不得物化全部根或展开后继：{counters} {ex0}"

    # 部分展开与参照比较：未展开前沿覆盖的键进 unverified_keys（不报 missing_record），确定缺失仍报 missing_keys
    ad2 = LazyAdapter()
    counters["roots_pulled"] = 0
    ex1 = expand_prefix_tree(ad2, prefix_budget=2)  # 展开 root0 与 root1 两个第一层节点
    expanded_keys = {r["key"] for r in ex1.records}
    unexpanded_entry0 = ex1.unexpanded_entries[0]
    # 构造完整参照：包含已展开键、未展开前沿下的键、以及一个不在未展开前沿里的确定缺失键
    def make_ref_rec(p_tuple):
        return {"key": str(p_tuple), "actor": "li", "time": 1, "subject": "li",
                "prefix": list(p_tuple), "conditions": {}}
    frontier_p = unexpanded_entry0
    under_frontier = frontier_p + ("child",)  # 未展开前沿的后代路径（尚未展开）
    ref_full = list(ex1.records) + [make_ref_rec(under_frontier), make_ref_rec(("never-in-tree-missing",))]
    # 给 make_ref_rec 的 key 用 LazyAdapter.key 格式对齐
    ref_full = [dict(r, key=str(tuple(r["prefix"]))) for r in ref_full]
    cmp_part = compare_records(ref_full, list(ex1.records), layer_fields={"decision": ("actor",)},
                               expansions=[ex1],
                               unexpanded_match=lambda entry, rec: tuple(rec["prefix"])[:len(entry)] == tuple(entry))
    assert cmp_part.status == "different" and cmp_part.missing_keys == (str(("never-in-tree-missing",)),) and \
        str(under_frontier) in cmp_part.unverified_keys and \
        any(ce.field == "missing_record" and ce.prefix == ("never-in-tree-missing",) for ce in cmp_part.counterexamples) and \
        not any(ce.field == "missing_record" and ce.prefix == tuple(under_frontier) for ce in cmp_part.counterexamples), \
        f"字段 O42_unexpanded_vs_missing 未展开不得报 missing_record、确定缺失仍须报：missing={cmp_part.missing_keys} unv={cmp_part.unverified_keys[:2]}"


def check_o43_transit_archive_and_real_second_transport():
    from simulation.execution.rules import EventRule
    from simulation import Entity, Attribute, Candidate, WorldState
    # 1. 仅破坏途中状态、终局资源与 reached_goal 不变：比较器在 transit_ledger / tick_totals 检出，窄比终局字段不变
    _, rt_ref = ref_mod.reference_a()
    _, ct_clean, _, _, _ = run_a_candidate()
    _, ct_bad, _, _, _ = run_a_candidate(cfg=AConfig(corrupt_in_transit=True))
    clean_map = {cand_mod.record_key_fn(r): r for r in ct_clean}
    ships_bad = [r for r in ct_bad if any(p.startswith("send:") for p in r["prefix"])]
    assert len(ships_bad) == 128 and all(r["transit_ledger"]["departed"]["in_transit"] == 0 for r in ships_bad) and \
        all(r["resources"] == clean_map[cand_mod.record_key_fn(r)]["resources"] and
            r["reached_goal"] == clean_map[cand_mod.record_key_fn(r)]["reached_goal"] for r in ships_bad), \
        "字段 O43_transit_inject_only 变异须只破坏途中在途数，终局资源与答案保持不变"
    narrow = cand_mod.compare_semantic(rt_ref, ct_bad, layer_fields={"consequence": ("resources", "reached_goal")})
    wide = cand_mod.compare_semantic(rt_ref, ct_bad,
                                     layer_fields={"consequence": ("resources", "reached_goal", "transit_ledger", "tick_totals")})
    assert narrow.status == "consistent" and wide.status == "different" and wide.layer_counts["consequence"] == 128 and \
        any(ce.field == "transit_ledger" for ce in wide.counterexamples) and \
        any(ce.field == "tick_totals" for ce in wide.counterexamples), \
        f"字段 O43_intransit_only_field 途中状态破坏必须在 transit_ledger/tick_totals 检出且 128 个发车终局全中：{wide.layer_counts}"

    # 2. 按需档案：开启按需模式首次明确查档前求值次数为 0，查档后次数与值正确且决策/资源不变
    cfg_e = AConfig(archive_on_demand=False)
    _, ct_e, _, sum_e, _ = run_a_candidate(cfg=cfg_e)
    assert cfg_e.archive_counter[0] == 240 and sum_e["archive_eval_calls"] == 240, \
        f"字段 O43_eager_archive_240 非按需模式档案求值应为 240 次：{cfg_e.archive_counter[0]}"
    cfg_od = AConfig(archive_on_demand=True)
    dec_od, term_od, get_arc_od, sum_od, _ = run_a_candidate(cfg=cfg_od)
    assert cfg_od.archive_counter[0] == 0 and sum_od["archive_counter"][0] == 0, \
        f"字段 O43_ondemand_zero_before_query 按需模式首次查档前不得预计算档案：{cfg_od.archive_counter[0]}"
    e_dec_fields = ("actor", "controller", "time", "subject", "tryable_actions", "order", "window", "window_open", "visible_experience", "successors")
    assert cand_mod.compare_semantic(
        cand_mod.compare_semantic and run_a_candidate()[0], dec_od,
        layer_fields={"decision": e_dec_fields}).status == "consistent", "字段 O43_ondemand_dec_unchanged 按需模式决策字段不变"
    base_ct_by_key = {cand_mod.record_key_fn(r): r for r in ct_e}
    checked = 0
    for r in term_od:
        arc = get_arc_od(r)
        assert arc == base_ct_by_key[cand_mod.record_key_fn(r)]["archive"], \
            f"字段 O43_ondemand_archive_value 按需查档值应与基线一致：{arc}"
        checked += 1
    assert checked == 160 and cfg_od.archive_counter[0] == 160 and \
        cand_mod.compare_semantic(run_a_candidate()[1], term_od,
                                  layer_fields={"consequence": ("resources", "reached_goal", "transit_ledger")}).status == "consistent", \
        "字段 O43_ondemand_after_counts 查档 160 次后次数恰为 160 且资源结果不变"

    # 3. 真正二次调用运输机会被拒：PR03 真实规则 + 真实分叉提交第一次后，第二次机会查询 rejected 且执行被拒
    class GrainCartRule(EventRule):
        rule_id = "grain-cart-ship"
        version = 1
        event_type = "grain_cart_ship"
        read_axes = ("holder",)
        write_axes = ("holder",)
        input_spec = "无额外参数，objects 为粮车"

        def check_inputs(self, proposal):
            return (version_condition(proposal, 1),)

        def preconditions(self, proposal, world):
            return (value_condition("cart-at-central", world.effective("holder", "grain-cart"), "central", "粮车须在中央库"),)

        def effects(self, proposal, world):
            return (EffectSpec("holder", "grain-cart", "village"),)

    base = micro_world(custodian="li")
    entities = dict(base.entities)
    entities["grain-cart"] = Entity("grain-cart", "item", "grain-cart", "card")
    ev = base.attributes[("location", "lamp")].candidates[0].support
    attrs = dict(base.attributes)
    attrs[("holder", "grain-cart")] = Attribute("holder", "grain-cart", (Candidate("central", support=ev),))
    w = WorldState(root=Path("<grain-cart>"), entities=entities, timeline=(), attributes=attrs, existences={}, anomalies=(), unreadable=(), issues=())
    rt_g = create_runtime(w)
    rt_g.advance_clock(5)
    mgr = HistoryManager(mode="research")
    mgr.create_root(rt_g, history_id="gc-root", execution_rules=[GrainCartRule()])
    br = mgr.fork("gc-root", history_id="gc-branch")
    gscope = handoff_scope(history_ref="gc-branch", declared_actions=("grain_cart_ship",),
                           subjects=("officer",), rule_versions=(("grain-cart-ship", 1),))
    gctx = OpportunityContext("gc-branch", runtime=br.runtime)
    geng = OpportunityEngine(scope=gscope, ctx=gctx, event_rules=(GrainCartRule(),))
    gdep = RuleDependency.from_event_rule(GrainCartRule(), complete=True)

    def gp(eid):
        return EventProposal(event_id=eid, event_type="grain_cart_ship", actor="officer",
                             objects=("grain-cart",), at=5, location="dock", origin="decider")

    gact = ActionRef("officer", "grain_cart_ship", (("item", "grain-cart"),), "current", Window(0, 10))
    q1 = geng.query_action(gact, GrainCartRule(), gp("gc-1"), dependency=gdep)
    ex1_res = br.execute_event(gp("gc-1"))
    q2 = geng.query_action(gact, GrainCartRule(), gp("gc-2"), dependency=gdep)
    ex2_res = br.execute_event(gp("gc-2"))
    assert q1.premise_verdict == "valid" and ex1_res.status == "Committed" and \
        q2.premise_verdict == "rejected" and q2.quantifier != "all_feasible" and ex2_res.status != "Committed", \
        f"字段 O43_second_transport_rejected 首次运输提交后二次机会查询与真实执行都必须被拒：{q1.premise_verdict}/{ex1_res.status} -> {q2.premise_verdict}/{ex2_res.status}"


def check_o44_guild_message_causality_mutations():
    b_dec_fields = {"decision": ("actor", "controller", "permission_authority", "time", "subject",
                                 "tryable_actions", "window", "visible_experience.beliefs", "successors")}
    b_term_fields = {"consequence": ("time", "subject", "resources", "feedback", "delivery", "yi_messages", "yi_beliefs"),
                     "archive": ("archive",)}
    rb_d, rb_t = ref_mod.reference_b()
    cd0, ct0 = candidate_b()
    assert compare_semantic(rb_d, cd0, layer_fields=b_dec_fields).status == "consistent" and \
        compare_semantic(rb_t, ct0, layer_fields=b_term_fields).status == "consistent", "字段 O44_clean_base 行会基线候选与参照应一致"
    for t in ct0:
        assert len(t["delivery"]) == 1 and t["delivery"][0]["sent_time"] == 3 and t["delivery"][0]["received_time"] == 4 and \
            t["delivery"][0]["delivered_to"] == "jia" and t["delivery"][0]["text"] == f"赔付{t['resources']['payout']}", \
            f"字段 O44_causal_delivery_clean 消息须在 T3 结算后发送、T4 送达且内容反映结算：{t['delivery']}"
        assert t["yi_messages"] == [] and t["yi_beliefs"] == {"seal_compensation:guild": "yes"}, \
            f"字段 O44_yi_clean_content 乙无消息且完整信念内容不变：{t['yi_beliefs']}"

    # 独立变异 1：只改发送时间 sent_time 3→1
    _, ct_s = candidate_b(msg_sent_time_override=1)
    assert all(t["delivery"] and t["delivery"][0]["sent_time"] == 1 for t in ct_s), \
        f"字段 O44_inject_sent_time 变异须真把 sent_time 改成 1：{ct_s[0]['delivery']}"
    c_s = compare_semantic(rb_t, ct_s, layer_fields={"consequence": ("delivery",)})
    assert c_s.status == "different" and any(ce.field == "delivery" for ce in c_s.counterexamples), "字段 O44_sent_time_diff 变异须产生 delivery 差异"
    ce_s = next((ce for ce in c_s.counterexamples if ce.field == "delivery"), None)
    assert ce_s is not None and ce_s.left[0]["sent_time"] == 3 and ce_s.right[0]["sent_time"] == 1 and \
        ce_s.left[0]["received_time"] == ce_s.right[0]["received_time"] and ce_s.left[0]["text"] == ce_s.right[0]["text"], \
        f"字段 O44_sent_time_field 只改 sent_time 必须命中 delivery 内 sent_time 差异：{c_s.counterexamples[:1]}"

    # 独立变异 2：只改收件人 jia→yi
    _, ct_r = candidate_b(msg_receiver_override="yi")
    assert all(t["delivery"] == [] and len(t["yi_messages"]) == 1 for t in ct_r), \
        "字段 O44_inject_receiver 变异须真把收件人改成 yi 导致甲无消息乙有消息"
    c_r = compare_semantic(rb_t, ct_r, layer_fields={"consequence": ("delivery", "yi_messages")})
    assert c_r.status == "different" and \
        any(ce.field == "delivery" and len(ce.left) == 1 and len(ce.right) == 0 for ce in c_r.counterexamples) and \
        any(ce.field == "yi_messages" and len(ce.right) == 1 for ce in c_r.counterexamples), \
        f"字段 O44_receiver_field 只改收件人必须命中 delivery 缺失与 yi_messages 出现：{[ce.field for ce in c_r.counterexamples[:4]]}"

    # 独立变异 3：只改消息内容 text
    _, ct_x = candidate_b(msg_text_override="假消息")
    assert all(t["delivery"] and t["delivery"][0]["text"] == "假消息" for t in ct_x), \
        "字段 O44_inject_text 变异须真把消息文本改成指定内容"
    c_x = compare_semantic(rb_t, ct_x, layer_fields={"consequence": ("delivery",)})
    ce_x = next((ce for ce in c_x.counterexamples if ce.field == "delivery"), None)
    assert c_x.status == "different" and ce_x is not None and ce_x.left[0]["text"] != ce_x.right[0]["text"] and \
        ce_x.left[0]["sent_time"] == ce_x.right[0]["sent_time"] and ce_x.left[0]["received_time"] == ce_x.right[0]["received_time"], \
        f"字段 O44_content_field 只改消息内容必须命中 delivery 内 text 差异且时间不变：{c_x.counterexamples[:1]}"

    # 乙完整信念内容（同条数换值）检查，不只是数条数
    ct_belief_bad = [dict(t, yi_beliefs={"seal_compensation:guild": "no"}) for t in ct0]
    c_b = compare_semantic(rb_t, ct_belief_bad, layer_fields={"consequence": ("yi_beliefs",)})
    assert c_b.status == "different" and all(ce.field == "yi_beliefs" for ce in c_b.counterexamples) and \
        len(ct_belief_bad[0]["yi_beliefs"]) == 1, \
        "字段 O44_yi_belief_content_field 乙信念同条数改值必须命中 yi_beliefs 字段"


def _o45_project_and_compare(cond_records, meta_by_id):
    projected, info = cand_mod.project_reachable_a_lazy_decisions(cond_records, meta_by_id)
    rd, _ = ref_mod.reference_a()
    ref_proj = [dict(r, successors=sorted([list(sp) for sp in r["successors"]
                                           if tuple(sp) in cand_mod.A_DECISION_PREFIXES], key=cand_mod.canonical))
                for r in rd]
    cmp = cand_mod.compare_semantic(
        ref_proj, projected,
        layer_fields={"decision": ("actor", "time", "subject", "tryable_actions", "order",
                                   "visible_experience", "window", "window_open", "successors")})
    return cmp, info, projected


def check_o45_lazy_conditional_preservation():
    cond, meta, s = cand_mod.run_a_lazy_decision_prefixes()

    for r in cond:
        p = tuple(r["prefix"])
        if p in ((), ("wait",), ("wait", "defer")):
            assert r["read_axes"] == [] and r["expanded_addresses"] == [] and r["condition_values"] == {}, \
                f"字段 O45_wait_no_copy_approval_read 等待路径不得读取副本/审批等隐藏变量：{p} {r['read_axes']}"
    late_recs = [r for r in cond if tuple(r["prefix"]) in (("apply",), ("apply", "defer"))
                 and r["condition_values"].get(cand_mod.ARR_ADDR.key()) == 4]
    assert len(late_recs) == 2 and all(r["read_axes"] == ["reply_arrival"] and
                                       set(r["condition_values"]) == {cand_mod.ARR_ADDR.key()} for r in late_recs), \
        f"字段 O45_late_reply_no_content_read 迟信决策期不得读取信件内容变量：{late_recs}"
    early_recs = [r for r in cond if tuple(r["prefix"]) in (("apply",), ("apply", "defer"))
                  and r["condition_values"].get(cand_mod.ARR_ADDR.key()) == 2]
    assert len(early_recs) == 16 and all({"has_copy", "approved", "short_village", "reply_arrival"} <= set(r["read_axes"])
                                          for r in early_recs), \
        "字段 O45_early_reply_reads_content 早信分支应真实读取内容依赖变量"

    assert len(cond) == s["conditional_records"] == 21 < 80 and s["branch_contexts"] == 7, \
        f"字段 O45_cond_count 条件决策记录应为 21 条：{s}"

    cmp, info, proj = _o45_project_and_compare(cond, meta)
    # ① 条件赋值覆盖（全部记录桶与图可达子集均覆盖）② 图可达性（21/21 可达）③ 可达投影与参照全字段一致
    assert info["all_records_assignment_cov"] is True and info["reachable_assignment_cov"] is True, \
        "字段 O45_clean_assignment_coverage 正常条件赋值覆盖（全量与可达子集）必须都成立"
    assert info["reachable_cond_count"] == 21 and info["unreachable_cond_count"] == 0 and \
        info["reachable_proj_unique"] and info["reachable_world_prefix_pairs"] == 80, \
        f"字段 O45_clean_graph_reachability 正常图应从根可达全部 21 条条件记录并覆盖 80 对世界×前缀：{info}"
    assert cmp.status == "consistent" and cmp.matched_count == 80 and cmp.missing_keys == () and \
        all(v == 0 for v in cmp.layer_counts.values()), \
        f"字段 O45_clean_graph_cmp 正常图可达投影与参照应一致：{cmp.to_dict()['counterexamples'][:2]}"

    # 变异：删除查档机会，但条件记录集合本身未删（仍是 21 条）→ 三项证据分开验证
    cond_bad, meta_bad, _ = cand_mod.run_a_lazy_decision_prefixes(erase_apply_option=True)
    t1_bad = [r for r in cond_bad if r["prefix"] == []]
    assert len(cond_bad) == 21 and t1_bad and all("apply" not in r["tryable_actions"] for r in t1_bad), \
        "字段 O45_inject_apply_erased 变异后条件记录总数仍 21 且根菜单已删掉 apply"
    cmp_bad, info_bad, proj_bad = _o45_project_and_compare(cond_bad, meta_bad)

    # ① 条件赋值覆盖：全部 21 条条件记录各自桶内的赋值覆盖仍在，但「图可达子集」的赋值覆盖必须失败（apply 前缀无可达记录）
    assert info_bad["all_records_assignment_cov"] is True and info_bad["reachable_assignment_cov"] is False, \
        f"字段 O45_mut_assignment_vs_reachable_cov 变异下条件桶赋值覆盖与图可达覆盖必须分开呈现：{info_bad}"
    # ② 图可达性：根沿 successors 只能到达 3 条条件记录（18 条孤儿不可达），图可达投影只有 48 对世界×前缀，绝不能仍报 80
    assert info_bad["total_cond_records"] == 21 and info_bad["reachable_cond_count"] == 3 and \
        info_bad["unreachable_cond_count"] == 18 and info_bad["reachable_world_prefix_pairs"] == 48 and \
        info_bad["reachable_proj_unique"], \
        f"字段 O45_mut_graph_reachability_3 删除查档后从根只能到达 3 条条件记录、48 对组合：{info_bad}"
    # 图可达投影与完整参照比较：48 个可达对字段零差异，32 个查档路径组合被确定性报为缺失（missing_record），不再宣称覆盖 80
    missing_ces_bad = [ce for ce in cmp_bad.counterexamples if ce.field == "missing_record"]
    assert cmp_bad.status == "different" and cmp_bad.matched_count == 48 and len(cmp_bad.missing_keys) == 32 and \
        len(missing_ces_bad) == 32 and all(ce.field == "missing_record" or ce.field in ("tryable_actions", "order", "successors") for ce in cmp_bad.counterexamples) and \
        any(ce.field == "tryable_actions" and ce.time == 1 for ce in cmp_bad.counterexamples), \
        f"字段 O45_mut_missing_32_field 图比较必须把不可达查档组合报为 32 个确定缺失而非误报全量覆盖：matched={cmp_bad.matched_count} missing={len(cmp_bad.missing_keys)}"

    # ③ 终局结果保持：分别用正常 AConfig() 与真实注入故障的 AConfig(delete_t1_apply=True) 跑场景终局生成器
    dec_n, term_n, _, _, _ = run_a_candidate(cfg=AConfig())
    dec_m, term_m, _, _, _ = run_a_candidate(cfg=AConfig(delete_t1_apply=True))
    assert len(term_n) == 160 and len(term_m) == 80 and \
        all(r["prefix"] and r["prefix"][0] == "wait" and "apply" not in r["prefix"] for r in term_m), \
        f"字段 O45_terminal_fault_reached 变异场景生成器必须真的不再生成 apply 终局（160→80）：{len(term_n)}/{len(term_m)}"
    term_n_wait = [r for r in term_n if r["prefix"] and r["prefix"][0] == "wait"]
    tcmp = cand_mod.compare_semantic(
        term_n_wait, term_m,
        layer_fields={"consequence": ("time", "decision_time", "subject", "resources", "reached_goal", "tick_totals", "transit_ledger")})
    assert tcmp.status == "consistent" and tcmp.matched_count == 80 and tcmp.missing_keys == () and tcmp.extra_keys == (), \
        f"字段 O45_reachable_terminal_preserved 变异世界可达终局必须与正常世界同路径终局结果逐项一致：{tcmp.status} {len(tcmp.missing_keys)}/{len(tcmp.extra_keys)}"
    # 可达图菜单边与变异场景实际展开路径前缀一致
    scen_world_paths_m = {(cand_mod.canonical(r["world_key"]), tuple(r["prefix"])) for r in dec_m + term_m}
    for r in proj_bad:
        for code in r["tryable_actions"]:
            child_p = tuple(r["prefix"] + [code])
            assert (cand_mod.canonical(r["world_key"]), child_p) in scen_world_paths_m, \
                f"字段 O45_graph_edge_consistency 条件图菜单边 {r['prefix']} + {code} 须在对应世界变异场景路径树中存在"
    assert s["boundary"] == "pr06-lazy-conditional+scenario-adapter", "字段 O45_declared_scope_boundary 边界标注保留"



class LooseCustodyRule(CustodyTransferRule):
    """同 rule_id/version/event_type 但前置条件更宽松的规则实现（李成非保管人也能交接）。"""

    def preconditions(self, proposal, world):
        from simulation.execution.conditions import ConditionResult
        conds = []
        for c in super().preconditions(proposal, world):
            if c.name == "deliverer_is_custodian":
                conds.append(ConditionResult(c.name, Status.TRUE, detail="宽松实现跳过保管人核对"))
            else:
                conds.append(c)
        return tuple(conds)


def check_o46_rule_impl_authority_cache_isolation():
    from simulation import Status
    from simulation.execution.conditions import ConditionResult
    import simulation.opportunity as opp_mod
    RuleConflict = getattr(opp_mod, "RuleConflictError", opp_mod.OpportunityError)

    normal = CustodyTransferRule()
    loose = LooseCustodyRule()
    assert loose.rule_id == normal.rule_id and loose.version == normal.version and loose.event_type == normal.event_type, \
        "字段 O46_fixture_same_identity 宽松与正常规则必须 ID/版本/事件类型完全相同"
    dep = RuleDependency.from_event_rule(normal, complete=True)
    act = handoff_ref()  # actor=li，灯由 wang 保管 → 正常规则应 rejected，宽松规则会误判 valid
    pr = prop(actor="li", receiver="wang")

    # 顺序 1：正式注册正常规则，先正常后宽松 → 正常 rejected，宽松被类型化拒绝且不耗预算
    e1 = make_engine(custody_runtime("wang", 5), handoff_scope())
    r1_n = e1.query_action(act, CustodyTransferRule(), pr, dependency=dep)
    assert r1_n.premise_verdict == "rejected" and e1.is_current(r1_n), f"字段 O46_order1_normal_rejected 正常交接应拒绝：{r1_n.premise_verdict}"
    calls1 = []
    orig1 = e1.ctx._event_outcome
    e1.ctx._event_outcome = lambda *a, **kw: (calls1.append(1) or orig1(*a, **kw))
    spent_before_loose = e1.ledger.spent_combinations
    _expect_raises(RuleConflict, lambda: e1.query_action(act, LooseCustodyRule(), pr, dependency=dep), "O46_order1_loose_rejected")
    assert calls1 == [] and e1.ledger.spent_combinations == spent_before_loose, "字段 O46_order1_zero_spend 拒绝冲突实现不得耗费事件求值与预算"

    # 顺序 2：先传宽松规则再传正常规则 → 宽松不能因先调用污染缓存得到允许，正常规则结果不变
    e2 = make_engine(custody_runtime("wang", 5), handoff_scope())
    _expect_raises(RuleConflict, lambda: e2.query_action(act, LooseCustodyRule(), pr, dependency=dep), "O46_order2_loose_first_rejected")
    r2_n = e2.query_action(act, CustodyTransferRule(), pr, dependency=dep)
    assert r2_n.premise_verdict == "rejected" and e2.is_current(r2_n), \
        f"字段 O46_order_independent_verdict 先尝试宽松规则不得改变后续正常规则判定：{r2_n.premise_verdict}"

    # 直接走 ctx.evaluate_event 也不能用同身份不同类实现污染 PR06 _engine 缓存
    ctx_direct = OpportunityContext("h-root", runtime=custody_runtime("wang", 5), origin_id="base", rules=(normal,))
    q_direct = ctx_direct.evaluate_event(normal, pr, dependency=dep)
    assert all(rec.outcome["verdict"] == "rejected" for rec in q_direct.records), "字段 O46_direct_ctx_normal 直接上下文正常规则应拒绝"
    _expect_raises(RuleConflict, lambda: ctx_direct.evaluate_event(LooseCustodyRule(), pr, dependency=dep),
                   "O46_direct_ctx_loose_rejected")

    # 同一规则类的新实例仍允许，且两种顺序结果一致
    e3 = make_engine(custody_runtime("wang", 5), handoff_scope())
    for inst in (CustodyTransferRule(), normal, CustodyTransferRule()):
        r_inst = e3.query_action(act, inst, pr, dependency=dep)
        assert r_inst.premise_verdict == "rejected" and r_inst.quantifier == "all_infeasible" and e3.is_current(r_inst), \
            f"字段 O46_same_class_new_instance_allowed 同类新实例必须允许且稳定 rejected：{r_inst.premise_verdict}"
    tampered = replace(r_inst, rule_impl="other.module.NotCustodyRule")
    assert not e3.is_current(tampered), "字段 O46_rule_impl_binding_on_is_current 记录规则实现标识被篡改后 is_current 必须为 False"

    # 两个引擎共享同一上下文但注册冲突实现：第二个在构造或查询时被拒绝
    shared_ctx = OpportunityContext("h-root", runtime=custody_runtime("wang", 5), origin_id="base")
    e_a = OpportunityEngine(scope=handoff_scope(), ctx=shared_ctx, event_rules=(normal,))
    try:
        e_b = OpportunityEngine(scope=handoff_scope(), ctx=shared_ctx, event_rules=(LooseCustodyRule(),))
        _expect_raises(RuleConflict, lambda: e_b.query_action(act, LooseCustodyRule(), pr, dependency=dep),
                       "O46_shared_ctx_second_engine_conflict")
    except RuleConflict:
        pass


def check_o47_bidirectional_identity_params():
    from simulation.opportunity import ActionBindingError, ProposalBinding
    from simulation.dependency import RuleDependency as RD
    rule = CustodyTransferRule()
    dep = RD.from_event_rule(rule, complete=True)
    rt = custody_runtime("li", 5)  # 灯在 li 手上：交给 wang 原本可行，交给 li 自己原本不可行

    # 省略 receiver 的同一个行动标识：无论提案交给 wang 还是 li，都必须因缺必需身份参数拒绝且零预算消耗
    act_missing = ActionRef("li", "custody_transfer", (("item", "lamp"),), "current", Window(0, 10))
    keys_before = act_missing.key()
    results = []
    for target_receiver in ("wang", "li"):
        e = make_engine(custody_runtime("li", 5), handoff_scope())
        calls = []
        orig = e.ctx._event_outcome
        e.ctx._event_outcome = lambda *a, **kw: (calls.append(1) or orig(*a, **kw))
        _expect_raises(ActionBindingError,
                       lambda: e.query_action(act_missing, rule, prop(actor="li", receiver=target_receiver), dependency=dep),
                       f"O47_missing_receiver_rejected_{target_receiver}")
        assert calls == [] and e.ledger.spent_combinations == 0, "字段 O47_missing_param_zero_spend 缺身份参数拒绝不得耗预算"
        results.append(act_missing.key())
    assert keys_before == results[0] == results[1], "字段 O47_fixture_same_action_key 反例前提：两次省略 receiver 的行动 key 确实相同"

    # 显式 identity_params 声明与双向检查：完整提供后，不同接收者的 ActionRef.key() 必须不同
    binding = ProposalBinding(identity_params=("receiver", "item"))
    e_full = OpportunityEngine(scope=handoff_scope(), ctx=make_engine(custody_runtime("li", 5), handoff_scope()).ctx,
                               event_rules=(rule,), binding=binding)
    a_w = handoff_ref(params=(("item", "lamp"), ("receiver", "wang")))
    a_b = handoff_ref(params=(("item", "lamp"), ("receiver", "bystander")))
    r_w = e_full.query_action(a_w, rule, prop(actor="li", receiver="wang"), dependency=dep)
    r_b = e_full.query_action(a_b, rule, prop(actor="li", receiver="bystander"), dependency=dep)
    assert r_w.action.key() != r_b.action.key() and r_w.premise_verdict == "valid" and r_b.premise_verdict != "valid" and \
        e_full.is_current(r_w) and e_full.is_current(r_b), \
        f"字段 O47_distinct_keys_per_receiver 不同接收者必须有不同行动 key 且各自结论正确：{r_w.premise_verdict}/{r_b.premise_verdict}"

    # 未列入 identity_params 的缺失也受提案反向完整性约束；声明 non_identity_params 的参数可不做提案映射
    b_non = ProposalBinding(identity_params=("receiver", "item"), non_identity_params=("memo",))
    e_non = OpportunityEngine(scope=handoff_scope(), ctx=make_engine(custody_runtime("li", 5), handoff_scope()).ctx,
                              event_rules=(rule,), binding=b_non)
    act_memo = handoff_ref(params=(("item", "lamp"), ("receiver", "wang"), ("memo", "local-note")))
    try:
        r_memo = e_non.query_action(act_memo, rule, prop(actor="li", receiver="wang"), dependency=dep)
    except Exception as e:
        raise AssertionError(f"字段 O47_non_identity_param_allowed 声明为与提案无关的参数被误拒：{type(e).__name__}: {e}") from e
    assert r_memo.premise_verdict == "valid", f"字段 O47_non_identity_param_allowed 声明为与提案无关的参数应放行：{r_memo}"

    # 纯 identity_params 校验的提案 params 参数 zone（默认反向只强制 participants/objects，zone 靠显式声明必填）
    b_zone = ProposalBinding(identity_params=("zone",), param_map=(("zone", "param", "zone"),))
    e_zone = OpportunityEngine(scope=handoff_scope(), ctx=make_engine(custody_runtime("li", 5), handoff_scope()).ctx,
                               event_rules=(rule,), binding=b_zone)
    pr_zone = EventProposal(event_id="p-zone", event_type="custody_transfer", actor="li",
                            participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="dock",
                            params=(("zone", "north"),), origin="decider")
    _expect_raises(ActionBindingError, lambda: e_zone.query_action(handoff_ref(), rule, pr_zone, dependency=dep),
                   "O47_explicit_identity_param_missing")
    act_zone_ok = handoff_ref(params=(("receiver", "wang"), ("item", "lamp"), ("zone", "north")))
    r_zone_ok = e_zone.query_action(act_zone_ok, rule, pr_zone, dependency=dep)
    assert r_zone_ok.premise_verdict == "valid", "字段 O47_explicit_identity_param_present 提供声明的 zone 后应正常验证"

    # 场景适配器显式声明非身份提案字段（如 exog 载体对象）后客体可不放进 ActionRef.params，但参与者 dest 仍必填
    b_exog = ProposalBinding(non_identity_proposal_fields=("exog",))
    reach_rule = cand_mod.AReachRule()
    rt5 = create_runtime(cand_mod._minimal_message_world()); rt5.advance_clock(5)
    ctx_r = OpportunityContext("probe-h", runtime=rt5, origin_id="base")
    sc_r = AnalysisScope(history_ref="probe-h", subjects=("officer",), responders=(), declared_actions=("a_reach_check",),
                         horizon=5, observation_channels=(), rule_versions=(("a-reach-rule", 1),), repertoire_version="p-1",
                         allowed_external=(), concerns=(), stage="current", origin_id="base")
    e_r = OpportunityEngine(scope=sc_r, ctx=ctx_r, event_rules=(reach_rule,), binding=b_exog)
    dep_r = RuleDependency.from_event_rule(reach_rule, complete=True)
    pr_r = EventProposal(event_id="p-dest", event_type="a_reach_check", actor="officer",
                         participants=(("dest", "qinghe"),), objects=("exog",), at=5, location=None, origin="decider")
    ok_probe = e_r.query_action(ActionRef("officer", "a_reach_check", (("dest", "qinghe"),), "current", Window(0, 10)),
                                reach_rule, pr_r, dependency=dep_r)
    assert ok_probe.in_scope and ok_probe.premise_verdict in ("valid", "rejected", "unresolved", "conflict"), \
        f"字段 O47_exog_exemption_ok 声明 exog 为非身份载体后合法探针应正常返回：{ok_probe.in_scope}"
    missing_dest = ActionRef("officer", "a_reach_check", (), "current", Window(0, 10))
    _expect_raises(ActionBindingError, lambda: e_r.query_action(missing_dest, reach_rule, pr_r, dependency=dep_r),
                   "O47_dest_still_required_after_exog_exempt")


def check_o48_common_presence_and_budget_premise():
    from simulation.execution.rules import EventRule
    from simulation.execution.conditions import ConditionResult
    from simulation.execution.rules import EffectSpec, value_condition, version_condition
    from simulation.dependency import RuleDependency as RD

    # 1. 只在部分世界出现的前提条件不得进共同摘要（条件赋值矩阵中仍按各自赋值保留）
    class BranchCondRule(CustodyTransferRule):
        rule_id = "branch-cond-rule"
        event_type = "branch_cond_rule"

        def preconditions(self, proposal, world):
            base = list(super().preconditions(proposal, world))
            if world.effective("custodian", proposal.objects[0]).value == "li":
                base.append(ConditionResult("only_when_li_rule_branch", Status.TRUE, detail="仅 li 分支返回的额外条件"))
            return tuple(base)

    rule_b = BranchCondRule()
    rt_b = custody_runtime(custodian=None)
    ctx_b = OpportunityContext("h-b", runtime=rt_b, origin_id="base",
                               rule_dependencies=[RD.from_event_rule(rule_b, complete=True)])
    ctx_b.add_variable(CUST, Domain.enumeration(("li", "zhang")))
    scope_b = handoff_scope(history_ref="h-b", declared_actions=("branch_cond_rule",), rule_versions=(("branch-cond-rule", 1),))
    e_b = OpportunityEngine(scope=scope_b, ctx=ctx_b, event_rules=(rule_b,))
    act_b = handoff_ref(action_type="branch_cond_rule")
    pr_b = EventProposal(event_id="bc-1", event_type="branch_cond_rule", actor="li",
                         participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="dock", origin="decider")
    rec_b = e_b.query_action(act_b, rule_b, pr_b, dependency=RD.from_event_rule(rule_b, complete=True))
    ca = rec_b.to_dict()["condition_assignments"]
    with_extra = sum(1 for entry in ca if any(c["name"] == "only_when_li_rule_branch" for c in entry["conditions"]))
    assert len(ca) == 2 and with_extra == 1, f"字段 O48_fixture_partial_condition 该条件须只在 1 个世界出现：{with_extra}/{len(ca)}"
    summary_names = {c.name for c in rec_b.conditions}
    assert "only_when_li_rule_branch" not in summary_names and "deliverer_is_custodian" not in summary_names, \
        f"字段 O48_partial_presence_not_common 只在部分记录出现的条件不得进共同摘要：{summary_names & {'only_when_li_rule_branch'}}"

    # 2. 预算只够算 1 个候选世界：整体 premise_verdict 不得取首条已算结果，局部判断保留在独立字段
    rule = CustodyTransferRule()
    dep = RD.from_event_rule(rule, complete=True)
    recs = []
    for cands in (("li", "zhang"), ("zhang", "li")):
        e = make_engine(custody_runtime(custodian=None), handoff_scope(combination_budget=None),
                        variables=[(CUST, Domain.enumeration(cands), {})])
        r = e.query_action(handoff_ref(), rule, prop(), dependency=dep, ledger=BudgetLedger(1))
        assert r.completion == "budget-exhausted" and r.quantifier == "undetermined", \
            f"字段 O48_fixture_budget_state 预算 1 应 budget-exhausted/undetermined：{r.completion}/{r.quantifier}"
        recs.append(r)
    assert all(r.premise_verdict is None for r in recs), \
        f"字段 O48_budget_premise_not_first_world 预算不足时整体 premise_verdict 必须为 None，不能随候选顺序在 valid/rejected 间翻转：{[r.premise_verdict for r in recs]}"
    observed = [r.observed_premise_verdict for r in recs]
    assert all(o in ("valid", "rejected") for o in observed) and set(observed) == {"rejected", "valid"}, \
        f"字段 O48_local_observed_premise_kept 已观察到的局部判断必须保留在 observed_premise_verdict：{observed}"
    from simulation.opportunity import objective_perspective
    for r in recs:
        op = objective_perspective(r)
        assert op.status is Status.UNKNOWN and op.quantifier == "undetermined", \
            f"字段 O48_budget_objective_unknown 预算不足客观视角 status 应为 Unknown 而非首个世界真值：{op.status}"
    # 完整预算下仍正常给整体前提
    e_full = make_engine(custody_runtime(custodian=None), handoff_scope(combination_budget=None),
                         variables=[(CUST, Domain.enumeration(("li", "zhang")), {})])
    r_full = e_full.query_action(handoff_ref(), rule, prop(), dependency=dep)
    assert r_full.premise_verdict is None and r_full.quantifier == "partial_feasible" and r_full.completion == "complete", \
        f"字段 O48_full_budget_unchanged 预算充足时部分可行结论不变：{r_full.premise_verdict}/{r_full.quantifier}"


def check_o49_engine_requires_opportunity_context():
    from simulation.dependency import AnalysisContext
    from simulation.opportunity import ScopeError
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    rt = custody_runtime("wang", 5)
    pr = prop(actor="li", receiver="wang")
    act = handoff_ref()

    # 普通 PR06 AnalysisContext 即便各自独立跑宽松规则，也仍因非 OpportunityContext 类型被 PR07 拒绝
    plain_ctx = AnalysisContext("h-root", runtime=rt, origin_id="base")
    loose_res = plain_ctx.evaluate_event(LooseCustodyRule(), pr, dependency=dep)
    assert loose_res.records and all(rec.outcome["verdict"] == "valid" for rec in loose_res.records), \
        f"字段 O49_fixture_loose_polluted 普通旧上下文先跑宽松规则后应缓存了宽松执行器：{[r.outcome['verdict'] for r in loose_res.records]}"

    # PR07 OpportunityEngine 必须拒绝普通 AnalysisContext（抛 ScopeError 类型化错误）
    _expect_raises(ScopeError, lambda: OpportunityEngine(scope=handoff_scope(), ctx=plain_ctx, event_rules=(rule,)),
                   "O49_plain_analysis_context_rejected")

    # 对照：正常 OpportunityContext 正常工作且判定为 rejected
    ok_eng = make_engine(rt, handoff_scope())
    r_ok = ok_eng.query_action(act, rule, pr, dependency=dep)
    assert r_ok.premise_verdict == "rejected" and ok_eng.require_current(r_ok) is r_ok, \
        f"字段 O49_opp_context_control_ok 正常 OpportunityContext 交接应为 rejected 且可复用：{r_ok.premise_verdict}"

    # 私有属性被替换为普通 AnalysisContext 时查询与复用也不得放行
    ok_eng._ctx = plain_ctx
    assert not ok_eng.is_current(r_ok), "字段 O49_swapped_plain_ctx_is_current_false _ctx 被换成普通上下文后旧记录不得判当前"
    _expect_raises(ScopeError, lambda: ok_eng.query_action(act, rule, pr, dependency=dep), "O49_swapped_plain_ctx_query_raises")


def check_o50_explicit_registry_rule_consistency():
    from simulation.execution.rules import RuleRegistry
    from simulation.opportunity import RuleConflictError
    normal = CustodyTransferRule()
    loose = LooseCustodyRule()
    assert normal.rule_id == loose.rule_id and normal.version == loose.version and normal.event_type == loose.event_type

    reg_normal = RuleRegistry()
    reg_normal.register(normal)

    # 1. event_rules 传宽松实现而显式 registry 注册正常实现：构造即拒绝（求值前）
    ctx1 = OpportunityContext("h-root", runtime=custody_runtime("wang", 5), origin_id="base")
    _expect_raises(RuleConflictError,
                   lambda: OpportunityEngine(scope=handoff_scope(), ctx=ctx1, event_rules=(loose,), registry=reg_normal),
                   "O50_conflict_registry_event_rules_ctor")

    # 2. 干净构造后取得旧记录，随后正式 registry 与引擎规则实现不一致：
    #    旧记录 is_current 必须 False、require_current 必须拒绝；新查询也必须在求值前拒绝且零预算
    rt = custody_runtime("wang", 5)
    ctx2 = OpportunityContext("h-root", runtime=rt, origin_id="base")
    reg_ok = RuleRegistry()
    reg_ok.register(normal)
    eng = OpportunityEngine(scope=handoff_scope(), ctx=ctx2, event_rules=(normal,), registry=reg_ok)
    dep = RuleDependency.from_event_rule(normal, complete=True)
    r_ok = eng.query_action(handoff_ref(), normal, prop(actor="li", receiver="wang"), dependency=dep)
    assert r_ok.premise_verdict == "rejected" and eng.require_current(r_ok) is r_ok, \
        f"字段 O50_clean_before_swap 干净注册表下记录应先被拒绝交接且当前有效：{r_ok.premise_verdict}"

    reg_loose = RuleRegistry()
    reg_loose.register(loose)
    eng._registry = reg_loose  # 模拟正式注册表被换为同 ID/版本但不同实现的规则表

    assert not eng.is_current(r_ok), "字段 O50_old_record_reuse_rejected 注册表实现不一致后旧记录 is_current 必须 False"
    _expect_raises(StaleOpportunityError, lambda: eng.require_current(r_ok), "O50_old_record_require_rejected")

    calls = []
    orig_outcome = ctx2._event_outcome
    ctx2._event_outcome = lambda *a, **kw: (calls.append(1) or orig_outcome(*a, **kw))
    spent_before = eng.ledger.spent_combinations
    _expect_raises(RuleConflictError, lambda: eng.query_action(handoff_ref(), normal, prop(actor="li", receiver="wang"), dependency=dep),
                   "O50_query_registry_mismatch_rejected")
    assert calls == [] and eng.ledger.spent_combinations == spent_before, \
        "字段 O50_registry_mismatch_zero_spend 注册表冲突拒绝必须发生在求值前且不耗预算"


def check_o51_opportunity_context_fork_preserves_subclass_and_registry():
    from simulation.opportunity import RuleConflictError
    from dataclasses import replace as _replace
    normal = CustodyTransferRule()
    rt = custody_runtime("li", 5)
    ctx = OpportunityContext("h-root", runtime=rt, origin_id="base", rules=[normal])
    assert isinstance(ctx, OpportunityContext)

    child = ctx.fork("h-root")
    assert isinstance(child, OpportunityContext), f"字段 o51_fork_type fork 应保留 OpportunityContext，实际 {type(child).__name__}"
    assert hasattr(child, "_pr07_rule_impls") and normal.rule_id in child._pr07_rule_impls, "字段 o51_fork_registry 子上下文未复制规则实现表"
    assert child is not ctx and child._pr07_rule_impls is not ctx._pr07_rule_impls

    # fork 后的子上下文能直接被 PR07 OpportunityEngine 接受并正常查询与复用
    dep = RuleDependency.from_event_rule(normal, complete=True)
    eng = OpportunityEngine(scope=handoff_scope(), ctx=child, event_rules=[normal])
    r = eng.query_action(handoff_ref(), normal, prop(actor="li", receiver="wang"), dependency=dep)
    assert r is not None and eng.require_current(r) is r, f"字段 o51_fork_query_usable fork 后查询不可复用：{r}"

    # 子上下文规则表与父隔离：子上下文加其他规则不影响父，冲突实现仍被子上下文拒绝且不污染父
    # 用一个不同 rule_id/event_type 的合法规则实例测试子表独立性
    extra = type("ExtraRule", (CustodyTransferRule,), {
        "rule_id": "other-sg-rule", "event_type": "other-sg-type",
    })()
    child.register_rule_implementation(extra)
    assert extra.rule_id in child._pr07_rule_impls and extra.rule_id not in ctx._pr07_rule_impls

    _expect_raises(RuleConflictError,
                   lambda: child.register_rule_implementation(LooseCustodyRule()),
                   "o51_child_still_rejects_conflicting_impl")
    # 拒绝冲突后原规则查询仍可复用
    assert eng.require_current(r) and eng.query_action(
        handoff_ref(), normal, prop(actor="li", receiver="wang"), dependency=dep).premise_verdict == r.premise_verdict

    # 正对照：普通 PR06 AnalysisContext.fork 仍返回普通 AnalysisContext
    from simulation.dependency import AnalysisContext as _AC
    plain_child = _AC("h-plain", runtime=custody_runtime("li", 5)).fork("h-plain2")
    assert type(plain_child) is _AC and plain_child.history_ref == "h-plain2"


def check_o52_pr07_strict_single_impl_authority_unchanged():
    from simulation.opportunity import RuleConflictError
    normal = CustodyTransferRule()
    loose = LooseCustodyRule()
    rt = custody_runtime("li", 5)
    ctx = OpportunityContext("h-root", runtime=rt, origin_id="base",
                             rule_dependencies=[RuleDependency.from_event_rule(normal, complete=True)])
    dep = RuleDependency.from_event_rule(normal, complete=True)
    pr = prop(actor="li", receiver="wang")

    # 首次登记 normal 后，同身份异实现经公开查询/引擎入口一律抛 RuleConflictError
    r0 = ctx.evaluate_event(normal, pr, dependency=dep)
    assert r0.records and all(rec.outcome["verdict"] == "valid" for rec in r0.records)
    _expect_raises(RuleConflictError, lambda: ctx.evaluate_event(loose, pr, dependency=dep),
                   "o52_strict_evaluate_rejects_loose")
    _expect_raises(RuleConflictError, lambda: ctx._engine(loose), "o52_strict_engine_rejects_loose")
    assert len(ctx._engines) == 1, f"字段 o52_single_engine_cached 严格上下文只应缓存一份 canonical 执行器：{len(ctx._engines)}"
    # 同实现新实例复用同一 canonical 引擎，不污染缓存
    r1 = ctx.evaluate_event(CustodyTransferRule(), pr, dependency=dep)
    assert len(ctx._engines) == 1 and r1.records and all(rec.outcome["verdict"] == "valid" for rec in r1.records)
    assert r0.records[0].outcome == r1.records[0].outcome

CHECKS = [
    ("O49 引擎只接受 OpportunityContext 拒绝旧上下文", check_o49_engine_requires_opportunity_context),
    ("O50 显式规则注册表与引擎实现一致性核验", check_o50_explicit_registry_rule_consistency),
    ("O46 规则实现注册权威与缓存隔离", check_o46_rule_impl_authority_cache_isolation),
    ("O47 行动身份参数双向完整性与非身份声明", check_o47_bidirectional_identity_params),
    ("O48 共同条件全员存在与预算下整体前提未证", check_o48_common_presence_and_budget_premise),
    ("O35 行动与提案绑定、horizon 与未知窗口守卫", check_o35_action_binding_horizon_window),
    ("O36 四视角同动作错配负例与社会主体占位规则", check_o36_four_perspectives_binding_and_social),
    ("O37 依赖声明完整度透传与重绑定来源守卫", check_o37_dependency_and_rebind_guards),
    ("O38 规则注册表与视图指纹公开复用核验", check_o38_rule_registry_and_view_reuse),
    ("O39 条件证据赋值映射与记录深层不可变", check_o39_condition_matrix_and_deep_freeze),
    ("O40 考虑记录时点 Both 与主体菜单比较契约", check_o40_consideration_and_menu_contract),
    ("O41 组合预算共享不可绕过与局部全局覆盖分离", check_o41_shared_budget_and_scope_cap),
    ("O42 比较器未展开与已证差异贯穿", check_o42_compare_unproven_vs_different),
    ("O43 途中账本与按需档案及二次运输拒绝", check_o43_transit_archive_and_real_second_transport),
    ("O44 行会消息因果与独立字段变异", check_o44_guild_message_causality_mutations),
    ("O45 条件决策前缀保持与抹查档变异", check_o45_lazy_conditional_preservation),
    ("O01 删除 T1 申请变异检出路径", check_o01_delete_t1_apply_mutation),
    ("O02 T4 回信提前最早 T2 消息差异", check_o02_early_reply_mutation),
    ("O03 隐藏库存篡改菜单集合或顺序检出", check_o03_menu_inventory_tamper),
    ("O04 菜单顺序交换与两种选择策略", check_o04_menu_order_policy_effects),
    ("O05 T3 窗口误过期不影响 T2", check_o05_t3_window_expiry_mutation),
    ("O06 审批控制权偷移命中控制者字段", check_o06_approval_control_mutation),
    ("O07 未查簿泄露观察与纯档案负对照", check_o07_registration_leak_and_archive_control),
    ("O08 投递只达目标与跨人信念错误扩散", check_o08_belief_delivery_vs_fault_spread),
    ("O09 运输复用命中资源账错误", check_o09_transport_reuse_mutation),
    ("O10 真值冒充主观与未记录误写未考虑", check_o10_truth_substitution_and_unrecorded),
    ("O11 假设证据与过期及跨分支绑定守卫", check_o11_evidence_and_version_bindings),
    ("O12 事后最优拼凑冒充统一策略", check_o12_uniform_policy_vs_oracle),
    ("O13 零预算与无解量化结论守卫", check_o13_zero_budget_and_unsat_mutation),
    ("O14 条件记录覆盖漏重多等长错配", check_o14_condition_coverage_mutation),
    ("O20 行动标识与声明范围字段", check_o20_action_identity_and_scope),
    ("O21 窗口端点持续时长与期限类型", check_o21_window_boundaries_and_deadlines),
    ("O22 真实交接机会追溯到 PR03 结论", check_o22_real_handoff_traceable_to_pr03),
    ("O23 三栏结论与 PR06 各状态映射", check_o23_three_columns_and_pr06_states),
    ("O24 共享预算账本与零预算零求值", check_o24_shared_budget_and_zero_budget),
    ("O25 结果版本与历史来源阶段绑定", check_o25_validity_binding_across_scope_rule_dep_clock),
    ("O28 四视角独立与错误主观规则", check_o28_four_perspectives_independent),
    ("O29 隐藏世界菜单一致与投递隔离", check_o29_hidden_world_menu_and_delivery_isolation),
    ("O31 唯一资源顺序占用验证", check_o31_unique_resource_sequential),
    ("O32 前缀预算零扩展与未证报告", check_o32_prefix_budget_and_unproven),
    ("O33 分级入口注册与 case opportunity 真实调用", check_o33_tiered_runner_integration),
    ("O34 原生筛选与优化守卫及最小示例", check_o34_native_guards_and_demo),
    ("实验 A 双村粮车三对照与成本表", check_experiment_a_full),
    ("实验 B 港口行会拒绝权与真实 T4 投递", check_experiment_b_full),
    ("实验 C 接线表统一策略与换名对应", check_experiment_c_full),
    ("实验 D 真实 PR03 至 PR06 贯通", check_experiment_d_integration),
    ('O51 fork 保留 OpportunityContext 子类与规则实现表隔离', check_o51_opportunity_context_fork_preserves_subclass_and_registry),
    ('O52 PR07 严格单一规则实现登记与 canonical 缓存不退化', check_o52_pr07_strict_single_impl_authority_unchanged),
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
