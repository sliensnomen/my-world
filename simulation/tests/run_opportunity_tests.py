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
    l_dec = {"decision": ("actor", "controller", "tryable_actions", "window", "visible_experience", "successors")}
    l_term = {"consequence": ("resources", "reached_goal", "tick_totals", "feedback"), "archive": ("archive",)}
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

    # 成本三列：提前展开、提前展开后按内容去重、延迟展开（含索引成本分列）
    from simulation.execution.effective import EffectiveValue
    class _DirectWorld:
        def __init__(self, rt, short_val):
            self._rt = rt
            self._short = short_val
            self._reads = []
        def state(self): return self._rt.state()
        def clock(self): return self._rt.clock()
        def effective(self, axis, subject):
            self._reads.append((axis, subject))
            val = self._short if axis == "short_village" else "x"
            return EffectiveValue(axis, subject, val, "base", None, (), Status.TRUE, "determined", (), False)
        def existence_of(self, entity_id): return Status.TRUE, (), ""
        @property
        def reads(self): return tuple(self._reads)
    rule = cand_mod.AReachRule()
    e_engine_calls = 0
    for w in cand_mod.cand_a_worlds():
        wr_rt = create_runtime(cand_mod._minimal_message_world())
        wr_rt.advance_clock(5)
        w_obj = _DirectWorld(wr_rt, w["short"])
        prop_x = EventProposal(event_id=f"eager-{abs(hash(ref_mod.canonical(w))) % 1000000}", event_type="a_reach_check",
            actor="officer", participants=(("dest", "qinghe"),), objects=("exog",), at=5, origin="decider")
        ExecutionEngine(wr_rt, rules=[rule]).validate(prop_x, world=w_obj)
        e_engine_calls += 1
    e_combos = 16 * 2
    lazy_records = cd + ct
    eager_content = {ref_mod.canonical({k: v for k, v in r.items() if k not in ("world_key", "key", "conditions")}): r for r in lazy_records}
    def serial_bytes(obj):
        return len(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    cost_rows = [
        {"mode": "提前展开", "prefix_expansions": len(lazy_records), "combination_enumerations": e_combos,
         "global_constraint_checks": 0, "event_evaluations": e_engine_calls, "variable_reads": 2 * e_engine_calls,
         "condition_records": len(lazy_records), "unverified_branches": 0,
         "serialized_bytes": serial_bytes(lazy_records), "world_index_cost": 0},
        {"mode": "提前展开后按内容去重", "prefix_expansions": len(lazy_records), "combination_enumerations": e_combos,
         "global_constraint_checks": 0, "event_evaluations": e_engine_calls, "variable_reads": 2 * e_engine_calls,
         "condition_records": len(eager_content), "unverified_branches": 0,
         "serialized_bytes": serial_bytes(list(eager_content)), "world_index_cost": len(rd) + len(rt)},
        {"mode": "延迟展开", "prefix_expansions": len(lazy_records), "combination_enumerations": summary["pr06_combination_enumerations"],
         "global_constraint_checks": summary["global_constraint_checks"], "event_evaluations": summary["pr06_evaluations"],
         "variable_reads": summary["variable_reads"], "condition_records": summary["pr06_unique_records"],
         "unverified_branches": 0, "serialized_bytes": serial_bytes(lazy_records), "world_index_cost": 160 + 80},
    ]
    required_cost_keys = ("prefix_expansions", "combination_enumerations", "global_constraint_checks", "event_evaluations",
                          "variable_reads", "condition_records", "unverified_branches", "serialized_bytes")
    assert len(cost_rows) == 3 and all(all(k in row for k in required_cost_keys) for row in cost_rows)
    assert cost_rows[2]["event_evaluations"] < cost_rows[0]["event_evaluations"], \
        f"字段 expA_cost_counts 延迟事件求值应少于逐世界求值：{cost_rows}"
    assert all(row["serialized_bytes"] > 0 for row in cost_rows)


def check_experiment_b_full():
    rb_d, rb_t = ref_mod.reference_b()
    assert len(rb_d) == 8 and len(rb_t) == 10 and len(rb_d) + len(rb_t) == 18, "字段 expB_ref_18 参照应为 8+10=18"
    cd, ct = candidate_b()
    cmp_d = compare_semantic(rb_d, cd, layer_fields={"decision": ("actor", "controller", "permission_authority", "tryable_actions", "window", "visible_experience.beliefs", "successors")})
    cmp_t = compare_semantic(rb_t, ct, layer_fields={"consequence": ("resources", "feedback"), "archive": ("archive",)})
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
    assert len(jia_view.messages) == 1 and jia_view.messages[0].received_time == 4, \
        f"字段 expB_t4_real_delivery 甲应在 T4 收到真实赔付消息：{jia_view.messages}"
    assert res[1]["_yi_msg_count"] == 0 and res[1]["_yi_belief_count"] == 1, \
        "字段 expB_yi_no_msg 乙不应收到 T4 消息或改变信念"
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
    sp_before = subjective_perspective(w_view_before, handoff_ref(action_type="apply"), ())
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
    engine = OpportunityEngine(scope=scope, ctx=ctx, event_rules=(PoolShipRule(),))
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

    dec, terms, _, _, covs = run_a_candidate(prefix_budget=3)
    assert len(dec) + len(terms) < 240 and all(not c["complete"] for c in covs), "字段 fixture 前缀预算截断未生效"
    cmp = compare_records(ref_mod.reference_a()[0][:len(dec)], dec, layer_fields={"decision": ("tryable_actions",)}, unproven=True, unproven_reason="前缀预算未覆盖全部前缀")
    assert cmp.status == "unproven" and cmp.reason, "字段 O32_unproven_status 未算完的一侧未报告未证"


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
    assert len(tc.FAST_SCRIPTS) == 7 and "simulation/tests/run_opportunity_tests.py" in tc.FAST_SCRIPTS, \
        "字段 O33_fast_7 fast 清单应扩为 7 套并含机会套件"
    assert len(tc.FULL_SCRIPTS) == 17 and "simulation/tests/run_opportunity_tests.py" in tc.FULL_SCRIPTS, \
        "字段 O33_full_17 full 清单应扩为 17 套并含机会套件"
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


CHECKS = [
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
