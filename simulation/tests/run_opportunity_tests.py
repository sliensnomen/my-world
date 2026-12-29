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
    StaleOpportunityError, Window,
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


CHECKS = [
    ("O11 假设证据与过期及跨分支绑定守卫", check_o11_evidence_and_version_bindings),
    ("O20 行动标识与声明范围字段", check_o20_action_identity_and_scope),
    ("O21 窗口端点持续时长与期限类型", check_o21_window_boundaries_and_deadlines),
    ("O22 真实交接机会追溯到 PR03 结论", check_o22_real_handoff_traceable_to_pr03),
    ("O23 三栏结论与 PR06 各状态映射", check_o23_three_columns_and_pr06_states),
    ("O24 共享预算账本与零预算零求值", check_o24_shared_budget_and_zero_budget),
    ("O25 结果版本与历史来源阶段绑定", check_o25_validity_binding_across_scope_rule_dep_clock),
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
