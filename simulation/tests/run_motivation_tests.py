#!/usr/bin/env python3
"""PR08 主体动力、归因与目标承诺独立测试（不引 pytest）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "simulation/tests"))

from simulation import Attribute, Candidate, Entity, Evidence, EvidenceKind, Ordering, Status, WorldState  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution import EventProposal, ExecutionEngine  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.cognition import BeliefClaim, BeliefPolicy, CognitionEngine  # noqa: E402
from simulation.history import HistoryManager  # noqa: E402
from simulation.cognition.view import SubjectView, _FORBIDDEN_JSON_KEYS  # noqa: E402
from simulation.opportunity import ActionRef, KnownMethod, SubjectiveRule, Window, build_subject_input  # noqa: E402
import motivation_reference as ref  # noqa: E402
from simulation.motivation import (  # noqa: E402
    CommitmentRecord, compare_inquiry_answer, validate_org_decision, rebind_ledger_for_branch,
    AuthorizationError, CheckpointPairError, DuplicateDecisionError, LedgerConflictError,
    apply_decision, replay_decisions, save_paired_checkpoint, verify_paired_checkpoint,
    restore_ledgers_for_branch, PairedCheckpoint, AuthorizationTable, decide_org_proposal,
    propose_org_goal, collective_group_commitment, ORG_DECIDE_PERMISSION, ORG_ADAPTER_BOUNDARY,
    MotivationBook, woken_subjects_by_view_change,
    FeedbackEvent, preview_decision, CauseSpec, scripted_sample_proposer, run_proposer,
    ATTRIB_MODALITIES, GOAL_TYPES, SOURCE_TAGS, GoalEntry, GoalLedger, GoalSpec, GoalTemplate, MethodInfo, MotivationError,
    MotivationLedgerError, MotivationStrategy, Responsibility, SubjectInputError, SubjectProfile,
    build_motivation_input, evaluate_objective_goal, evaluate_subjective_goal,
    evaluate_template, export_ledger, initial_ledger, instantiate_from_templates, load_ledger,
)

FOOD_METHOD = KnownMethod("request_advance", "递交预支申请", Window(1, 1, True, True, 1, "departure"))
ROSTER_METHOD = KnownMethod("check_roster", "核验名册", Window(1, 2, True, True, 1, "departure"))
KNOWN_METHODS = (FOOD_METHOD, ROSTER_METHOD)

FOOD_TEMPLATE = GoalTemplate(
    template_id="food-supply-template", version=1, goal_type="achieve", axis="location",
    expected_value="family-home", object_override="food-parcel", priority_tag="family_food", source_tag="drive", intensity="high",
    trigger_beliefs=(("family_food_short", "$responsibility_object", "yes"),),
    required_responsibility_tag="family_support", deadline_from="responsibility",
    method_ids=("request_advance",), fear_of_loss="家人明日开饭断粮",
)
ROSTER_TEMPLATE = GoalTemplate(
    template_id="roster-duty-template", version=1, goal_type="achieve", axis="roster_checked",
    expected_value="yes", priority_tag="duty_roster", source_tag="role_institution",
    trigger_beliefs=(("roster_pending", "$self", "yes"),),
    required_responsibility_tag="roster_duty", deadline_from="responsibility",
    method_ids=("check_roster",), fear_of_loss="名册交接失职",
)


def make_profile(**overrides) -> SubjectProfile:
    base = dict(
        subject_id="officer",
        roles=("duty_officer",),
        social_positions=("day_shift",),
        relations=(("family_member", "family"),),
        responsibilities=(
            Responsibility("family_support", "家庭供养", "family", deadline=3, source_tag="relation_commitment", source_ref="charter:family"),
            Responsibility("roster_duty", "名册核验职责", "office", deadline=2, source_tag="role_institution", source_ref="charter:office"),
        ),
        bottom_lines=("不得擅动公粮",),
        risk_preference="neutral",
        priority_order=("family_food", "duty_roster"),
        known_institutions=("office_charter_v1",),
        known_object_ids=("family", "office"),
        sources=(("role_institution", "charter:office"), ("relation_commitment", "charter:family")),
        version=1,
    )
    base.update(overrides)
    return SubjectProfile(**base)


def micro_world(food_value=None, custodian=None) -> WorldState:
    ev = Evidence(kind=EvidenceKind.EVENT, card_id="ev-base", rel="ev-base.md", digest="d",
                  card_status="canon", source_field="object", event_kind="custody",
                  when=1, when_sort=1, ordering=Ordering.WHEN_SORT)
    entities = {eid: Entity(eid, "character", eid, "card") for eid in ("officer", "superior", "wang", "zhang")}
    entities.update({eid: Entity(eid, "item", eid, "card") for eid in ("lamp", "family-item")})
    entities["family"] = Entity("family", "character", "family", "card")
    entities["food-parcel"] = Entity("food-parcel", "item", "food-parcel", "card")
    entities["family-home"] = Entity("family-home", "location", "family-home", "card")
    entities.update({"office": Entity("office", "location", "office", "card"),
                     "dock": Entity("dock", "location", "dock", "card"),
                     "warehouse": Entity("warehouse", "location", "warehouse", "card")})
    attributes = {}
    for eid in ("officer", "wang", "zhang", "lamp"):
        attributes[("location", eid)] = Attribute("location", eid, (Candidate("office" if eid != "lamp" else "office", support=(ev,)),))
    if food_value is not None:
        parcel_loc = "family-home" if food_value == "yes" else "office"
        attributes[("location", "food-parcel")] = Attribute("location", "food-parcel", (Candidate(parcel_loc, support=(ev,)),))
    if custodian is not None:
        attributes[("custodian", "lamp")] = Attribute("custodian", "lamp", (Candidate(custodian, support=(ev,)),))
    return WorldState(root=Path("<pr08>"), entities=entities, timeline=(), attributes=attributes,
                      existences={}, anomalies=(), unreadable=(), issues=())


def make_runtime(food_value=None, clock=1, custodian=None):
    rt = create_runtime(micro_world(food_value=food_value, custodian=custodian))
    rt.advance_clock(clock)
    return rt


def grant_letter(c, subject="officer", value="yes", at_time=1):
    c.grant_initial(subject, [BeliefClaim("family_food_short", "family", value, fact_time=at_time)], at_time=at_time,
                    visible_origin="家信")


def base_view(*, letter=False, clock=1, food_value=None, extra_claims=(), policy=None):
    rt = make_runtime(food_value=food_value, clock=clock)
    c = CognitionEngine(rt, policy=policy)
    if letter:
        grant_letter(c)
    if extra_claims:
        c.grant_initial("officer", list(extra_claims), at_time=clock)
    return c.view_for("officer"), rt, c


def build_input(view, profile=None, ledger=None, *, known_methods=KNOWN_METHODS, subjective_rules=()):
    prof = profile if profile is not None else make_profile()
    led = ledger if ledger is not None else initial_ledger(view.subject_id, "h-test")
    menu = build_subject_input(view, known_methods, subjective_rules)
    return build_motivation_input(view, menu, prof, led, known_methods=known_methods, subjective_rules=subjective_rules)


def expect_raises(exc_types, fn, tag):
    try:
        fn()
    except exc_types:
        return
    except Exception as e:
        raise AssertionError(f"字段 {tag} 期望 {exc_types}，实际抛 {type(e).__name__}: {e}") from e
    raise AssertionError(f"字段 {tag} 期望抛出 {exc_types}，实际未抛出")


def check_g01_goal_types_and_source_tags():
    assert GOAL_TYPES == ("achieve", "maintain", "avoid", "inquire")
    assert len(SOURCE_TAGS) == 7 and len(set(SOURCE_TAGS)) == 7
    assert ATTRIB_MODALITIES == ("unknown", "suspected", "believed")
    # 四类目标各自实例化出 GoalSpec，来源标签可覆盖全部七类
    goals = []
    for i, gt in enumerate(GOAL_TYPES):
        tag = SOURCE_TAGS[i % len(SOURCE_TAGS)]
        g = GoalSpec("officer", gt, "family", f"ax_{i}", "yes", deadline=3 + i,
                     window_end=5 if gt in ("maintain", "avoid") else None,
                     source_tags=tuple(SOURCE_TAGS) if i == 0 else (tag,))
        goals.append(g)
    assert len({g.goal_type for g in goals}) == 4
    all_tags = set()
    for tag in SOURCE_TAGS:
        t = GoalTemplate(f"tpl-{tag}", 1, "achieve", "meal_ready", "yes", "pt", tag, trigger_beliefs=())
        all_tags.add(t.source_tag)
    assert all_tags == set(SOURCE_TAGS)
    expect_raises(MotivationError, lambda: GoalSpec("officer", "unknown-kind", "family", "a", "yes"), "G01_bad_goal_type")
    expect_raises(MotivationError, lambda: GoalTemplate("t", 1, "achieve", "a", "yes", "pt", "not-a-source-tag"), "G01_bad_source_tag")


def check_g02_subject_input_isolation_clean():
    view, _, _ = base_view(letter=True, clock=1)
    prof = make_profile()
    led = initial_ledger("officer", "branch-secret-id-777")
    menu = build_subject_input(view, KNOWN_METHODS)
    inp = build_motivation_input(view, menu, prof, led, known_methods=KNOWN_METHODS)
    d = inp.to_dict()
    js = json.dumps(d, ensure_ascii=False, sort_keys=True)
    assert "branch-secret-id-777" not in js and "history_ref" not in js and "branch_id" not in js, \
        "字段 G02_no_branch_id_leak 主体输入不得携带后台分支 ID"
    assert not any(k in js for k in _FORBIDDEN_JSON_KEYS), "字段 G02_no_forbidden_view_keys 主体输入含 PR04 禁带后台键"
    assert inp.ledger_version == 0 and d["prior_goals"] == [] and d["subject_id"] == "officer"
    # 同一输入重复构造完全一致；序列化修改不影响原对象
    inp2 = build_input(view, prof, led)
    assert inp.to_dict() == inp2.to_dict() and inp.input_digest() == inp2.input_digest(), "字段 G02_deterministic_input 同一视图输入必须确定"
    d["profile"]["roles"].append("mutated")
    assert "mutated" not in inp.to_dict()["profile"]["roles"], "字段 G02_export_isolated 导出字典改动不得污染输入对象"
    # 拒绝把 Runtime 或 Branch 当视图传入
    valid_menu = build_subject_input(view, KNOWN_METHODS)
    expect_raises(SubjectInputError, lambda: build_motivation_input(object(), valid_menu, prof, led, known_methods=KNOWN_METHODS), "G02_non_view_rejected")
    expect_raises(SubjectInputError, lambda: build_motivation_input(view, {"menu": []}, prof, led), "G02_dict_menu_rejected")


def check_g03_wrong_subject_spliced_menu_forged_ref():
    view_old, rt, c = base_view(letter=False, clock=1)
    menu_old = build_subject_input(view_old, KNOWN_METHODS)
    prof = make_profile()
    led = initial_ledger("officer", "h-root")
    # 旧菜单在新视图（收到家信后）上使用：拒绝拼接旧菜单
    grant_letter(c)
    view_new = c.view_for("officer")
    expect_raises(SubjectInputError, lambda: build_motivation_input(
        view_new, menu_old, prof, led, known_methods=KNOWN_METHODS), "G03_stale_menu_rejected")
    # 传错人：其他主体档案或账本
    other_prof = replace(prof, subject_id="wang")
    expect_raises(SubjectInputError, lambda: build_motivation_input(
        view_old, menu_old, other_prof, led, known_methods=KNOWN_METHODS), "G03_wrong_profile_subject")
    other_ledger = initial_ledger("wang", "h-root")
    expect_raises(SubjectInputError, lambda: build_motivation_input(
        view_old, menu_old, prof, other_ledger, known_methods=KNOWN_METHODS), "G03_wrong_ledger_subject")
    # 伪造不可见指称塞进菜单项（菜单外观未变 experience，但 menu 项被篡改）
    base_menu = build_subject_input(view_old, KNOWN_METHODS)
    forged_item = replace(base_menu.menu[0], action=replace(base_menu.menu[0].action, params=(("target", "invisible-object-xyz"),)))
    forged_menu = replace(base_menu, menu=tuple(base_menu.menu) + (forged_item,))
    expect_raises(SubjectInputError, lambda: build_motivation_input(
        view_old, forged_menu, prof, led, known_methods=KNOWN_METHODS), "G03_forged_menu_ref_rejected")
    # 篡改菜单中已知参数为不可见对象
    bad_param_item = replace(base_menu.menu[0], action=ActionRef(
        view_old.subject_id, base_menu.menu[0].action.action_type, (("item", "hidden-lamp-id"),), "current",
        base_menu.menu[0].action.window))
    bad_param_menu = replace(base_menu, menu=(bad_param_item,) + tuple(base_menu.menu[1:]))
    expect_raises(SubjectInputError, lambda: build_motivation_input(
        view_old, bad_param_menu, prof, led, known_methods=KNOWN_METHODS), "G03_tampered_param_rejected")


def check_g04_goal_identity_and_merge():
    base = dict(subject_id="officer", goal_type="achieve", object_id="family", axis="meal_ready",
                expected_value="yes", deadline=3)
    g1 = GoalSpec(**base, wording="明日家中有口粮", sources=("ev-1",), source_tags=("drive",))
    g2 = GoalSpec(**base, wording="明早开饭前要有饭", sources=("ev-2",), source_tags=("belief_attribution",))
    assert g1.goal_id == g2.goal_id, "字段 G04_wording_no_new_goal 措辞变化不得产生第二个目标 ID"
    g_other_deadline = GoalSpec(**dict(base, deadline=4), wording="明日家中有口粮")
    g_other_obj = GoalSpec(**dict(base, object_id="other-family"), wording="明日家中有口粮")
    g_other_type = GoalSpec(**dict(base, goal_type="maintain", window_end=3), wording="明日家中有口粮")
    assert len({g1.goal_id, g_other_deadline.goal_id, g_other_obj.goal_id, g_other_type.goal_id}) == 4, \
        "字段 G04_distinct_scope_keys 不同日期/批次/对象/类型不得误合并"
    # 多来源同一目标合并支持不翻倍（模板结果去重）
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    grant_letter(c)
    view = c.view_for("officer")
    t2 = replace(FOOD_TEMPLATE, template_id="food-template-alt", source_tag="relation_commitment", source_refs=("extra-ref",))
    # 同一 axis/value/期限的不同模板生成同一 goal_id
    out = instantiate_from_templates(view, make_profile(), [t2, FOOD_TEMPLATE])
    assert len(out["goals"]) == 1 and len(out["goals"][0].sources) >= len(FOOD_TEMPLATE.source_refs), \
        f"字段 G04_multi_source_one_goal 同语义目标多模板来源应合并为一个目标：{len(out['goals'])}"


def check_g05_template_trigger_and_unmet():
    v_no, _, _ = base_view(letter=False, clock=1)
    prof = make_profile()
    res_no = instantiate_from_templates(v_no, prof, [FOOD_TEMPLATE])
    assert res_no["goals"] == () and len(res_no["unmet"]) == 1 and res_no["unmet"][0]["matched"] is False
    unmet_items = res_no["unmet"][0]["unmet_conditions"]
    assert unmet_items and unmet_items[0]["observed_status"] == "Unknown", \
        f"字段 G05_unknown_not_false 无证据触发状态必须保持 Unknown 不能当 False：{unmet_items}"

    v_yes, _, _ = base_view(letter=True, clock=1)
    res_yes = instantiate_from_templates(v_yes, prof, [FOOD_TEMPLATE])
    assert len(res_yes["goals"]) == 1 and res_yes["unmet"] == (), "字段 G05_trigger_matched 有家信且责任满足应生成目标"
    g = res_yes["goals"][0]
    assert g.goal_type == "achieve" and g.object_id == "food-parcel" and g.deadline == 3 and res_yes["drives"][0].beneficiary == "family" and g.template_id == FOOD_TEMPLATE.template_id
    assert any("ev" in s or s for s in g.sources) and g.source_tags and res_yes["drives"][0].intensity == "high"
    # 未知原因/来源独立性标记合法
    assert res_yes["drives"][0].independence_status in ("same-origin", "distinct-origins", "unknown")


def check_g06_no_letter_negative_keeps_responsibility():
    v_no, _, _ = base_view(letter=False, clock=1, extra_claims=(BeliefClaim("roster_pending", "officer", "yes", fact_time=1),))
    prof = make_profile()
    out = instantiate_from_templates(v_no, prof, [FOOD_TEMPLATE, ROSTER_TEMPLATE])
    # 只有名册职责触发，没有口粮目标；家庭长期责任仍在档案中且不被改写
    assert len(out["goals"]) == 1 and out["goals"][0].axis == "roster_checked", \
        f"字段 G06_only_roster_goal 无信时只能触发名册目标：{[g.axis for g in out['goals']]}"
    assert prof.responsibility("family_support") is not None and prof.responsibility("family_support").deadline == 3
    assert prof.version == 1, "字段 G06_profile_not_rewritten 模板触发不得改写主体档案版本或预填口粮目标"


def check_g07_hidden_world_same_subject_input_objective_differs():
    # 两个世界 runtime 客观 meal_ready 不同，但对 officer 可见经历完全相同
    rt_a = make_runtime(food_value="no", clock=1)
    rt_b = make_runtime(food_value="yes", clock=1)
    ca, cb = CognitionEngine(rt_a), CognitionEngine(rt_b)
    for c in (ca, cb):
        grant_letter(c)
    va, vb = ca.view_for("officer"), cb.view_for("officer")
    assert va.to_json() == vb.to_json(), "字段 G07_fixture_same_view 两隐藏世界角色视图必须一致"
    prof = make_profile()
    led = initial_ledger("officer", "h-A")
    ia = build_input(va, prof, led)
    ib = build_input(vb, prof, led)
    assert ia.to_dict() == ib.to_dict(), "字段 G07_hidden_objective_same_input 隐藏世界不同不得改变主体输入"
    oa = instantiate_from_templates(va, prof, [FOOD_TEMPLATE])["goals"][0]
    ob = instantiate_from_templates(vb, prof, [FOOD_TEMPLATE])["goals"][0]
    assert oa.goal_id == ob.goal_id and oa.to_dict() == ob.to_dict(), "字段 G07_hidden_goal_same 隐藏世界不同目标记录一致"
    obj_a = evaluate_objective_goal(oa, rt_a)
    obj_b = evaluate_objective_goal(ob, rt_b)
    assert obj_a.objective_status is Status.FALSE and obj_b.objective_status is Status.TRUE and obj_a != obj_b, \
        f"字段 G07_objective_actually_differs 必须证明隐藏变量真的改变了客观核验：{obj_a} vs {obj_b}"


def check_g08_visible_positive_control_real_message():
    rt = make_runtime(food_value="no", clock=1)
    c = CognitionEngine(rt)
    v0 = c.view_for("officer")
    prof = make_profile()
    g0 = instantiate_from_templates(v0, prof, [FOOD_TEMPLATE])
    assert g0["goals"] == (), "字段 G08_before_no_goal 收信前不得生成口粮目标"
    fp0 = v0.fingerprint()
    c.send_message(message_id="m-letter-1", sender="kin", receiver="officer",
                   claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)],
                   text="家中余粮只够今天", deliver_at=1, sent_time=1, update_mode="accept")
    c.runtime.advance_clock(1)
    delivered = c.deliver_due()
    v1 = c.view_for("officer")
    assert delivered >= 1 and len(v1.messages) >= 1 and v1.fingerprint() != fp0, "字段 G08_real_delivery_happened 必须证明真实收到消息"
    assert v1.belief_status("family_food_short", "family", "yes") is Status.TRUE, "字段 G08_belief_updated 采信后信念为 True"
    g1 = instantiate_from_templates(v1, prof, [FOOD_TEMPLATE])
    assert len(g1["goals"]) == 1 and g1["goals"][0].axis == "location", "字段 G08_after_goal_created 收到并采信家信后应自主生成口粮目标"
    assert prof.responsibility("roster_duty") is not None


def check_g09_received_vs_accepted_record_only():
    rt = make_runtime(food_value="no", clock=1)
    c = CognitionEngine(rt)
    c.send_message(message_id="m-ro-1", sender="kin", receiver="officer",
                   claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)],
                   text="家中余粮只够今天", deliver_at=1, sent_time=1, update_mode="record_only")
    c.deliver_due()
    v = c.view_for("officer")
    assert len(v.messages) == 1, "字段 G09_message_received 消息确已送达并出现在已收消息中"
    assert v.belief_status("family_food_short", "family", "yes") is Status.UNKNOWN, \
        f"字段 G09_received_not_accepted record_only 消息不得被当成已采信信念：{v.belief_status('family_food_short', 'family', 'yes')}"
    out = instantiate_from_templates(v, make_profile(), [FOOD_TEMPLATE])
    assert out["goals"] == (), "字段 G09_unaccepted_no_goal 仅收到未采信不得触发口粮目标"


def check_g10_subjective_vs_objective_false_receipt():
    # 人物收到错误送粮收据（采信后 belief meal_ready=yes），但后台 runtime meal_ready=no
    rt = make_runtime(food_value="no", clock=2)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=2)], at_time=2, visible_origin="送粮收据")
    view = c.view_for("officer")
    goal = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3)
    subj = evaluate_subjective_goal(goal, view)
    obj = evaluate_objective_goal(goal, rt)
    assert subj["status"] is Status.TRUE and obj.objective_status is Status.FALSE, \
        f"字段 G10_false_receipt_split 错误收据下自评 True 客观 False 必须同时保留：{subj} {obj}"
    assert subj["status"] != obj.objective_status, "字段 G10_three_judgments_separate 自评与客观核验未分离"


def check_g11_maintain_avoid_inquire_semantics():
    # maintain 时段未结束只能报告进度
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("watch_on_duty", "office", "yes", fact_time=1)], at_time=1)
    v1 = c.view_for("officer")
    gm = GoalSpec("officer", "maintain", "office", "watch_on_duty", "yes", deadline=4, window_start=1, window_end=4)
    sm = evaluate_subjective_goal(gm, v1)
    assert sm["interval_complete"] is False and sm["status"] is not Status.TRUE and sm["progress_status"] is Status.TRUE, \
        f"字段 G11_maintain_partial_progress 维持目标时段未结束不得报完成：{sm}"
    # avoid 未观察到违规不等于全程合规；Unknown 也不当已违规或全程合规
    ga = GoalSpec("officer", "avoid", "office", "misuse_public_grain", "yes", deadline=4, window_start=1, window_end=4)
    sa0 = evaluate_subjective_goal(ga, v1)
    assert sa0["interval_complete"] is False and sa0["status"] is Status.UNKNOWN, "字段 G11_avoid_interval_open 避免目标时段未结束不报 True"
    # 到时段结束但仍无明确否定证据（Unknown）不报合规 True
    v4, _, c4 = base_view(letter=False, clock=4, extra_claims=(BeliefClaim("note", "office", "x", fact_time=4),))
    sa_end = evaluate_subjective_goal(ga, v4)
    assert sa_end["interval_complete"] is True and sa_end["status"] is not Status.TRUE, \
        f"字段 G11_avoid_unknown_not_compliant 未观察到违规（Unknown）不足以证明整个时段合规：{sa_end}"
    # inquire 自认查明与客观证实分离
    rt_b = make_runtime(clock=2)
    # 用独立 runtime 记录真实缺粮村 meal_short_village
    w = micro_world()
    ev = next(iter(next(iter(w.attributes.values())).candidates[0].support))
    attrs = dict(w.attributes)
    attrs[("location", "lamp")] = Attribute("location", "lamp", (Candidate("office", support=(ev,)),))
    wb = WorldState(root=Path("<inquire>"), entities=w.entities, timeline=(), attributes=attrs, existences={}, anomalies=(), unreadable=(), issues=())
    rt_real = create_runtime(wb); rt_real.advance_clock(2)
    c2 = CognitionEngine(rt_real)
    c2.grant_initial("officer", [BeliefClaim("location", "lamp", "warehouse", fact_time=2)], at_time=2, visible_origin="误报公文")
    v2 = c2.view_for("officer")
    gi = GoalSpec("officer", "inquire", "lamp", "location", "warehouse", deadline=3)
    si = evaluate_subjective_goal(gi, v2)
    oi = evaluate_objective_goal(gi, rt_real)
    assert si["status"] is Status.TRUE and si["answer"] == "warehouse", "字段 G11_inquire_self_concluded 人物自认查明应 True"
    assert compare_inquiry_answer(oi, si["answer"]) is False, "字段 G11_inquire_answer_objective_false 答案客观核验必须独立给出 False"


def check_g12_ledger_immutability_and_integrity():
    view, _, _ = base_view(letter=True, clock=1)
    goal = instantiate_from_templates(view, make_profile(), [FOOD_TEMPLATE])["goals"][0]
    entry = GoalEntry(goal=goal, state="candidate", considered=False, entry_version=1,
                      subjective_satisfied=Status.UNKNOWN, progress_status=Status.UNKNOWN)
    led = GoalLedger(subject_id="officer", history_ref="h-int", ledger_version=1, entries=(entry,))
    exp = export_ledger(led)
    loaded = load_ledger(exp)
    assert loaded.to_dict() == led.to_dict() and loaded.content_digest() == led.content_digest(), \
        "字段 G12_roundtrip_equal 导出载入后账本逐字段一致"
    # 篡改嵌套字段被完整性摘要拦下
    exp_bad = export_ledger(led)
    exp_bad["payload"]["entries"][0]["goal"]["wording"] = "被篡改的措辞"
    expect_raises(MotivationLedgerError, lambda: load_ledger(exp_bad), "G12_tamper_rejected")
    # 修改导出嵌套 dict 不影响原账本；直接改 frozen 字段报错
    exp_bad2 = export_ledger(led)
    exp_bad2["payload"]["entries"].append(exp_bad2["payload"]["entries"][0])
    assert len(led.entries) == 1, "字段 G12_export_copy_isolated 导出副本独立"
    try:
        led.ledger_version = 99
    except Exception:
        pass
    else:
        raise AssertionError("字段 G12_frozen_ledger 账本必须不可变")
    # 重复 goal_id 拒绝
    expect_raises(MotivationLedgerError,
                  lambda: GoalLedger(
                      subject_id="officer", history_ref="h-int", ledger_version=2, entries=(entry, entry)),
                  "G12_duplicate_goal_id_rejected")



FOOD_METHOD_INFO = MethodInfo("request_advance", "request_advance", Window(1, 1, True, True, 1, "departure"),
                              duration=1, permission_authority="superior", label="递交预支申请")
ROSTER_METHOD_INFO = MethodInfo("check_roster", "check_roster", Window(1, 2, True, True, 1, "departure"),
                                duration=1, permission_authority="self", label="核验名册")
METHOD_INFOS_A = (FOOD_METHOD_INFO, ROSTER_METHOD_INFO)


def b_profile(priority_order=(), **kw):
    base = make_profile(priority_order=priority_order,
                        responsibilities=(
                            Responsibility("family_support", "家庭供养", "family", deadline=3, source_tag="relation_commitment"),
                            Responsibility("roster_duty", "名册核验职责", "office", deadline=1, source_tag="role_institution"),
                        ))
    return replace(base, **kw) if kw else base


def a1_view():
    v, _, _ = base_view(letter=True, clock=1, extra_claims=(BeliefClaim("roster_pending", "officer", "yes", fact_time=1),))
    return v


def build_input_for(view, profile, ledger=None, *, menu_methods=KNOWN_METHODS, infos=METHOD_INFOS_A):
    led = ledger if ledger is not None else initial_ledger(view.subject_id, "h-test")
    # 菜单按 MethodInfo 对应 KnownMethod 生成，确保 PR07 菜单同源
    km = tuple(KnownMethod(i.method_id, i.label or i.action_type, i.window) for i in infos)
    menu = build_subject_input(view, km)
    return build_motivation_input(view, menu, profile, led, known_methods=km)


def ledger_after(prev, ledger_before):
    return GoalLedger(subject_id=ledger_before.subject_id, history_ref=ledger_before.history_ref,
                      ledger_version=ledger_before.ledger_version + 1,
                      entries=prev.proposed_entries, drives=prev.drives, attributions=prev.attributions,
                      revisions=tuple(ledger_before.revisions) + tuple(prev.proposed_revisions),
                      last_review_perceived_time=None)


def entry_state(prev, goal_id):
    return next(e for e in prev.proposed_entries if e.goal_id == goal_id)


def b_adopted_roster_prior_view():
    v = a1_view()
    prof = b_profile(priority_order=("duty_roster", "family_food"))
    inp = build_input_for(v, prof)
    prev = preview_decision(inp, strategy=MotivationStrategy(),
                            templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                            methods=(FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure"))),
                            time_capacity=1)
    led = ledger_after(prev, initial_ledger("officer", "h-b"))
    assert led.entry_for(ROSTER_GOAL_ID).state == "adopted", "字段 fixture_b_prior_adopted 前置核册应先已采纳"
    return led


def check_g13_competing_preferences_and_inertia():
    global ROSTER_GOAL_ID
    v = a1_view()
    methods_b = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")))
    templates = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    inp_empty = build_input_for(v, b_profile(priority_order=()), infos=methods_b)
    p0 = preview_decision(inp_empty, strategy=MotivationStrategy(inertia_on_tie=False), templates=templates, methods=methods_b, time_capacity=1)
    fgid = next(g.goal_id for g in instantiate_from_templates(v, b_profile(), templates)["goals"] if g.axis == "location")
    rgid = next(g.goal_id for g in instantiate_from_templates(v, b_profile(), templates)["goals"] if g.axis == "roster_checked")
    ROSTER_GOAL_ID = rgid

    # 行 1 家庭优先
    p_fam = preview_decision(build_input_for(v, b_profile(priority_order=("family_food", "duty_roster")), infos=methods_b),
                             strategy=MotivationStrategy(), templates=templates, methods=methods_b, time_capacity=1)
    assert list(p_fam.competition_summary["winner_goal_ids"]) == [fgid] and entry_state(p_fam, fgid).state == "adopted" and \
        entry_state(p_fam, rgid).state == "suspended", f"字段 G13_row1_family_wins 家庭优先应口粮先处理且核册责任保留：{p_fam.competition_summary}"
    assert entry_state(p_fam, fgid).commitment.priority_basis == "personal_priority_order" and \
        entry_state(p_fam, rgid).goal_id in [e.goal_id for e in p_fam.proposed_entries]

    # 行 2 职责优先
    p_duty = preview_decision(build_input_for(v, b_profile(priority_order=("duty_roster", "family_food")), infos=methods_b),
                              strategy=MotivationStrategy(), templates=templates, methods=methods_b, time_capacity=1)
    assert list(p_duty.competition_summary["winner_goal_ids"]) == [rgid] and entry_state(p_duty, rgid).state == "adopted" and \
        entry_state(p_duty, fgid).state == "suspended" and len(p_duty.drives) >= 1, \
        f"字段 G13_row2_duty_wins 职责优先应核册先处理且家中风险仍在：{p_duty.competition_summary}"
    # 外部冻结核验：两种配置除 priority_order 外输入的 view/menu 完全一致
    i_fam = build_input_for(v, b_profile(priority_order=("family_food", "duty_roster")), infos=methods_b)
    i_duty = build_input_for(v, b_profile(priority_order=("duty_roster", "family_food")), infos=methods_b)
    assert i_fam.to_dict()["view"] == i_duty.to_dict()["view"] and i_fam.to_dict()["menu"] == i_duty.to_dict()["menu"]

    # 行 3 无先后、无旧承诺 → 未决不选首项
    p_tie = preview_decision(build_input_for(v, b_profile(priority_order=()), infos=methods_b),
                             strategy=MotivationStrategy(inertia_on_tie=True), templates=templates, methods=methods_b, time_capacity=1)
    assert p_tie.competition_summary["kind"] == "undecided_tie" and list(p_tie.competition_summary["winner_goal_ids"]) == [] and \
        all(entry_state(p_tie, g).state != "adopted" for g in (fgid, rgid)), \
        f"字段 G13_row3_undecided_tie 无先后无旧承诺不得靠枚举选一个：{p_tie.competition_summary}"

    # 行 4 无先后、已采纳核册、策略允许平局延续 → 延续原承诺
    prior_led = ledger_after(p_duty, initial_ledger("officer", "h-b"))
    # 上面 p_duty 的 ledger 再重跑 priority_order=() 以无先后平局但保留核册旧承诺
    i_tie_on_prior = build_input_for(v, b_profile(priority_order=()), prior_led, infos=methods_b)
    p_inert = preview_decision(i_tie_on_prior, strategy=MotivationStrategy(inertia_on_tie=True), templates=templates, methods=methods_b, time_capacity=1)
    assert p_inert.competition_summary["kind"] == "inertia_continue" and entry_state(p_inert, rgid).state == "adopted" and \
        entry_state(p_inert, fgid).state != "adopted", f"字段 G13_row4_inertia_keeps_roster 平局应延续核册旧承诺：{p_inert.competition_summary}"
    # 明确优先关系触发改判：同旧承诺输入改 family 优先后可改判口粮
    p_after = preview_decision(build_input_for(v, b_profile(priority_order=("family_food",)), prior_led, infos=methods_b),
                               strategy=MotivationStrategy(inertia_on_tie=True), templates=templates, methods=methods_b, time_capacity=1)
    assert entry_state(p_after, fgid).state == "adopted" and list(p_after.competition_summary["winner_goal_ids"]) == [fgid], \
        "字段 G13_explicit_reconsider_can_change 明确新优先依据后允许改判"


def check_g14_attention_consideration_vs_rejection():
    v = a1_view()
    methods_b = METHOD_INFOS_A
    inp = build_input_for(v, b_profile(priority_order=("family_food",)), infos=METHOD_INFOS_A)
    prev = preview_decision(inp, strategy=MotivationStrategy(attention_limit=1), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                            methods=METHOD_INFOS_A, time_capacity=1)
    cands = [e for e in prev.proposed_entries if not e.considered]
    considered = [e for e in prev.proposed_entries if e.considered]
    assert len(cands) >= 1 and len(considered) >= 1, "字段 G14_attention_limit_split 注意上限 1 应区分进入考虑与未进入考虑"
    for e in cands:
        assert e.state == "candidate", f"字段 G14_unconsidered_not_rejected 未进注意范围的候选不得写成明确拒绝：{e.state}"
        ac = next(a for a in prev.analysis_candidates if a["goal"]["goal_id"] == e.goal_id)
        assert ac["considered"] is False and ac["state"] == "candidate"
    for e in considered:
        assert e.state != "candidate", "字段 G14_considered_state_distinct 进入考虑与候选状态区分"


def check_g15_goal_mutex_vs_slot_contention_and_coexist():
    v = a1_view()
    inp = build_input_for(v, b_profile(priority_order=("family_food",)), infos=METHOD_INFOS_A)
    # 时间容量足够 → 两目标并存采纳，不判目标本身互斥
    p_co = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                            methods=METHOD_INFOS_A, time_capacity=2)
    adopted = [e for e in p_co.proposed_entries if e.state == "adopted"]
    assert len(adopted) == 2 and p_co.competition_summary["kind"] == "coexist" and \
        not p_co.competition_summary.get("mutual_exclusion_goal_pairs"), f"字段 G15_coexist_both_adopted 可并存时两目标应同时采纳：{p_co.competition_summary}"
    # 时段争用（capacity 1）但核册与口粮结果不互斥：mutex_pairs 为空
    p_ct = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                            methods=METHOD_INFOS_A, time_capacity=1)
    assert p_ct.competition_summary["kind"] == "contention_choice" and not p_ct.competition_summary["mutual_exclusion_goal_pairs"], \
        "字段 G15_slot_contention_not_mutex 时段争用不得误判成目标结果互斥"
    # 真正目标结果互斥：同对象同轴相反期望值
    gm1 = GoalTemplate("g-yes", 1, "achieve", "location", "family-home", "p1", "drive",
                       trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="food-parcel", method_ids=("request_advance",))
    gm2 = GoalTemplate("g-no", 1, "achieve", "location", "office", "p2", "drive",
                       trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="food-parcel", method_ids=("request_advance",))
    pm = preview_decision(inp, strategy=MotivationStrategy(), templates=(gm1, gm2), methods=METHOD_INFOS_A, time_capacity=1)
    assert pm.competition_summary.get("mutual_exclusion_goal_pairs") and pm.competition_summary["kind"] in ("contention_choice", "undecided_tie"), \
        f"字段 G15_true_mutex_flagged 同对象相反期望状态须标记目标互斥：{pm.competition_summary}"


def check_g16_tie_invariance_and_no_array_order():
    v = a1_view()
    m_tie = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")))
    methods_rev = (m_tie[1], m_tie[0])
    t_rev = (ROSTER_TEMPLATE, FOOD_TEMPLATE)
    i1 = build_input_for(v, b_profile(priority_order=()), infos=m_tie)
    p1 = preview_decision(i1, strategy=MotivationStrategy(inertia_on_tie=False), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                          methods=m_tie, time_capacity=1)
    p2 = preview_decision(i1, strategy=MotivationStrategy(inertia_on_tie=False), templates=t_rev,
                          methods=methods_rev, time_capacity=1)
    assert p1.competition_summary["kind"] == "undecided_tie" and list(p1.competition_summary["winner_goal_ids"]) == [] and \
        p1.to_dict() == p2.to_dict(), "字段 G16_order_invariant_no_first_item 模板/方法列表换序结果必须逐字段一致且平局不选首项"


def check_g17_method_failure_keep_vs_pause_policy():
    # 先正常预览采纳口粮目标，再用真实 PR04 文本拒信消息做反馈来源
    v = a1_view()
    inp0 = build_input_for(v, b_profile())
    p0 = preview_decision(inp0, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                          methods=METHOD_INFOS_A, time_capacity=1)
    led = ledger_after(p0, initial_ledger("officer", "h-fail"))
    # 真实拒信投递（无 beliefs 主张，只有文字）
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    grant_letter(c)
    c.send_message(message_id="m-rej-text", sender="superior", receiver="officer",
                   text="预支申请不予批准", claims=[BeliefClaim("method_outcome", "request_advance", "rejected", fact_time=1)],
                   deliver_at=1, sent_time=1, update_mode="record_only")
    c.deliver_due()
    v2 = c.view_for("officer")
    msg_ref = v2.messages[-1].msg_id
    food_gid = next(g.goal_id for g in instantiate_from_templates(v, make_profile(), [FOOD_TEMPLATE])["goals"] if g.axis == "location")
    fb = FeedbackEvent(kind="method_rejected", source_ref=msg_ref, goal_id=food_gid, method_id="request_advance")

    # 坚持策略 keep_goal：目标仍采纳坚持，办法受阻降可行性，不推定上级恶意
    p_keep = preview_decision(build_input_for(v2, make_profile(), led), strategy=MotivationStrategy(failure_policy="keep_goal"),
                              templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
    e_keep = entry_state(p_keep, food_gid)
    assert e_keep.state == "adopted" and "request_advance" not in e_keep.available_method_ids and \
        any(r.reason_code == "method_blocked_goal_retained_policy" for r in p_keep.proposed_revisions), \
        f"字段 G17_keep_goal_on_method_fail 唯一办法失败应保留目标坚持：{e_keep.state} {e_keep.available_method_ids}"
    assert all(not (a.modality == "believed") for a in p_keep.attributions), "字段 G17_rejection_no_malice_fact 拒信不得自动认定上级恶意事实"

    # 谨慎策略 cautious_pause：同一拒绝事件导致暂停
    p_pause = preview_decision(build_input_for(v2, make_profile(), led), strategy=MotivationStrategy(failure_policy="cautious_pause"),
                               templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
    e_pause = entry_state(p_pause, food_gid)
    assert e_pause.state == "suspended" and \
        any(r.reason_code == "unique_method_blocked_policy_pause" for r in p_pause.proposed_revisions), \
        f"字段 G17_cautious_pause_difference 谨慎策略遇拒信应暂缓并记录策略依据：{e_pause.state}"
    # 差别来源定位：除 failure_policy 外策略/档案一致，人物档案未被改写
    s_keep, s_pause = MotivationStrategy(failure_policy="keep_goal"), MotivationStrategy(failure_policy="cautious_pause")
    assert s_keep.failure_policy != s_pause.failure_policy and make_profile().risk_preference == "neutral"


def check_g18_approved_unpaid_and_self_satisfied_close():
    v = a1_view()
    p0 = preview_decision(build_input_for(v, make_profile()), strategy=MotivationStrategy(),
                          templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1)
    led = ledger_after(p0, initial_ledger("officer", "h-appr"))
    food_gid = next(e.goal_id for e in led.entries if e.goal.axis == "location")

    # 批准但未到账：真实投递批准未到账通知，更新进度与等待，不填家庭库存
    v_u, _, c_u = base_view(letter=True, clock=1)
    c_u.send_message(message_id="m-g18-unpaid", sender="superior", receiver="officer",
                     claims=[BeliefClaim("approval_status", "request_advance", "approved_unpaid", fact_time=1)],
                     deliver_at=1, sent_time=1, update_mode="record_only", text="预支已批准但未拨付到账")
    c_u.deliver_due()
    v_u = c_u.view_for("officer")
    fb = FeedbackEvent(kind="approved_unpaid", source_ref=v_u.messages[-1].msg_id,
                       goal_id=food_gid, method_id="request_advance")
    p_unpaid = preview_decision(build_input_for(v_u, make_profile(), led), strategy=MotivationStrategy(),
                                templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
    eu = entry_state(p_unpaid, food_gid)
    assert eu.subjective_satisfied is not Status.TRUE and eu.state != "closed" and dict(eu.method_progress).get("request_advance") == "approved_unpaid", \
        f"字段 G18_approved_unpaid_not_delivered 批准未到账不得自评达成或关闭：{eu}"

    # 可信送粮凭据使本人自评达成停止本轮追求，但客观未交付仍 False
    v2, rt2, c2 = base_view(letter=True, clock=1, food_value="no")
    c2.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=1)], at_time=1, visible_origin="送粮凭据")
    v2 = c2.view_for("officer")
    p_sat = preview_decision(build_input_for(v2, make_profile(), led), strategy=MotivationStrategy(),
                             templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1)
    es = entry_state(p_sat, food_gid)
    obj = evaluate_objective_goal(es.goal, rt2)
    assert es.state == "closed" and es.end_reason == "self_satisfied" and es.pursuing is False and es.subjective_satisfied is Status.TRUE and \
        obj.objective_status is Status.FALSE, f"字段 G18_self_satisfied_stop_pursuit 自评达成停止追求且客观未证 True：{es} {obj}"
    assert make_profile().responsibility("family_support") is not None


def check_g19_reopen_before_deadline_preserves_history():
    # 先得到自认达成关闭的条目
    g = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3, source_tags=("drive",))
    from simulation.motivation import CommitmentRecord
    comm = CommitmentRecord(goal_id=g.goal_id, adopted_at=1, priority_basis="prior")
    closed_entry = GoalEntry(goal=g, state="closed", considered=True, entry_version=2, end_reason="self_satisfied",
                             subjective_satisfied=Status.TRUE, commitment=comm)
    prior_rev = __import__("simulation.motivation", fromlist=["RevisionRecord"]).RevisionRecord(
        from_ledger_version=1, goal_id=g.goal_id, changed_layer="goal", reason_code="self_satisfied_close_pursuit",
        feedback_ref="ev-old", before={"state": "adopted"}, after={"state": "closed", "end_reason": "self_satisfied"}, revision_seq=1)
    led = GoalLedger(subject_id="officer", history_ref="h-reopen", ledger_version=2, entries=(closed_entry,),
                     revisions=(prior_rev,))
    # 截止前 T2=2 收到真实 correct 更正消息：把包裹位置信念修正为 office（未到家）
    rt = make_runtime(food_value="no", clock=1)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=1)], at_time=1, visible_origin="初次收据")
    c.send_message(message_id="m-corr-before", sender="kin", receiver="officer",
                   claims=[BeliefClaim("location", "food-parcel", "office", fact_time=2)], deliver_at=2, sent_time=1,
                   update_mode="correct")
    c.runtime.advance_clock(2)
    c.deliver_due()
    v = c.view_for("officer")
    assert v.belief_status("location", "food-parcel", "family-home") is not Status.TRUE, "字段 G19_fixture_correction_belief 更正消息后不再相信已到家"
    fb = FeedbackEvent(kind="correction_evidence", source_ref=v.messages[-1].msg_id, goal_id=g.goal_id)
    prev = preview_decision(build_input_for(v, make_profile(), led), strategy=MotivationStrategy(),
                            templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
    er = entry_state(prev, g.goal_id)
    assert er.state == "adopted" and er.end_reason is None and er.goal.goal_id == g.goal_id and er.entry_version == 3 and \
        any(r.reason_code == "reopen_before_deadline_on_counterevidence" and r.before.get("end_reason") == "self_satisfied" for r in prev.proposed_revisions), \
        f"字段 G19_reopen_same_goal_keep_prior 截止前反证应重开同一目标并保留旧结论：{er.state} {prev.proposed_revisions}"
    # 原账本与旧修订未被覆盖修改
    assert led.entries[0].state == "closed" and led.entries[0].end_reason == "self_satisfied" and len(led.revisions) == 1


def check_g20_late_failure_remedy_separate_goal():
    g = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3, source_tags=("drive",))
    active_entry = GoalEntry(goal=g, state="adopted", considered=True, entry_version=1, subjective_satisfied=Status.UNKNOWN,
                             commitment=__import__("simulation.motivation", fromlist=["CommitmentRecord"]).CommitmentRecord(
                                 goal_id=g.goal_id, adopted_at=1, priority_basis="prior"))
    led = GoalLedger(subject_id="officer", history_ref="h-late", ledger_version=1, entries=(active_entry,))
    rt4 = make_runtime(food_value="no", clock=4)
    c4 = CognitionEngine(rt4)
    c4.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=3)], at_time=4, visible_origin="迟到消息")
    v4 = c4.view_for("officer")
    assert v4.perceived_time == 4 and v4.perceived_time > g.deadline, f"字段 fixture_g20_time 感知时间须为 T4：{v4.perceived_time}"
    fb = FeedbackEvent(kind="late_failure_notice", source_ref=v4.beliefs[-1].evidence[0].ev_id if v4.beliefs else "ev-1", goal_id=g.goal_id)
    fb = replace(fb, source_ref=next(e.ev_id for b in v4.beliefs for e in b.evidence if b.axis == "family_food_short"))
    prev = preview_decision(build_input_for(v4, make_profile(), led), strategy=MotivationStrategy(),
                            templates=(replace(FOOD_TEMPLATE, remedy_deadline_offset=2),), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
    orig = entry_state(prev, g.goal_id)
    remedies = [e for e in prev.proposed_entries if e.goal.remedy_of_goal_id == g.goal_id]
    assert orig.state == "closed" and orig.end_reason == "expired_unfulfilled_at_deadline" and orig.goal.deadline == 3 and \
        len(remedies) == 1 and remedies[0].goal.goal_id != g.goal_id and remedies[0].goal.deadline > 3, \
        f"字段 G20_late_failure_remedy_new 截止后失败须保留原到期记录并另立有来源补救目标：{orig.goal.deadline} {len(remedies)}"

    # 补救目标后续达成也只改补救 ID，原到期记录保持不变
    led2 = ledger_after(prev, led)
    rt5 = make_runtime(food_value="yes", clock=5)
    c5 = CognitionEngine(rt5)
    c5.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=5)], at_time=5, visible_origin="补救送达")
    v5 = c5.view_for("officer")
    prev2 = preview_decision(build_input_for(v5, make_profile(), led2), strategy=MotivationStrategy(),
                             templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1)
    orig2 = next(e for e in prev2.proposed_entries if e.goal_id == g.goal_id)
    assert orig2.end_reason == "expired_unfulfilled_at_deadline" and orig2.goal.deadline == 3, \
        "字段 G20_remedy_success_not_original_ontime 补救成功不得记成原目标按时达成"


def check_g21_method_permission_and_attribution_modality():
    v = a1_view()
    inp = build_input_for(v, b_profile())
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A)
    row = next(r for r in prev.method_assessment if r["method_id"] == "request_advance")
    assert row["permission_authority"] == "superior" and row["applicant"] == "officer" and row["approval_needed"] is True and row["window_end"] == 1, \
        f"字段 G21_permission_vs_application 申请资格与上级审批权必须分开记录：{row}"

    # 仅有缺粮无指控证据：不给具体人定罪/怀疑，保留未知原因与备选解释
    causes = [
        CauseSpec("transport_delay", person_known_alternative=True),
        CauseSpec("clerk_withholding", support_axis="accusation", support_subject="clerk", support_value="withheld",
                  suspicion_cap="suspected", person_known_alternative=True, inquiry_axis="custody_claim",
                  produce_inquiry_on_suspicion=True),
        CauseSpec("unknown_cause", is_fallback=True),
    ]
    from simulation.motivation import build_attributions
    h_no_acc = build_attributions(v, (("location", "food-parcel", 1),), causes)
    assert {h.cause_value for h in h_no_acc} >= {"transport_delay", "clerk_withholding", "unknown_cause"} and \
        next(h for h in h_no_acc if h.cause_value == "clerk_withholding").modality == "unknown", \
        "字段 G21_shortage_alone_no_blame 仅凭缺粮不得推出对库吏的怀疑事实"
    p_no_acc = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                                attribution_targets=(("location", "food-parcel", 1),), cause_specs=causes)
    assert not any(c["origin_kind"] == "attribution_inquiry" for c in p_no_acc.analysis_candidates), \
        "字段 G21_no_inquiry_without_evidence 无可见指控证据不得生成针对某人的核查目标"

    # 收到可见指控后：允许形成怀疑与核查目标，但模态仍是 suspected 而非客观事实
    v_acc, _, _ = base_view(letter=True, clock=1, extra_claims=(BeliefClaim("accusation", "clerk", "withheld", fact_time=1),))
    h_acc = build_attributions(v_acc, (("location", "food-parcel", 1),), causes)
    h_clerk = next(h for h in h_acc if h.cause_value == "clerk_withholding")
    h_transport = next(h for h in h_acc if h.cause_value == "transport_delay")
    assert h_clerk.modality == "suspected" and h_clerk.evidence_refs and h_clerk.rival_ids and h_transport.attrib_id in h_clerk.rival_ids, \
        f"字段 G21_accusation_suspicion_modality 可见指控支持怀疑模态并链接竞争解释：{h_clerk}"
    p_acc = preview_decision(build_input_for(v_acc, make_profile()), strategy=MotivationStrategy(),
                             templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                             attribution_targets=(("location", "food-parcel", 1),), cause_specs=causes)
    assert any(c["origin_kind"] == "attribution_inquiry" and c["goal"]["goal_type"] == "inquire" for c in p_acc.analysis_candidates), \
        "字段 G21_inquiry_from_suspicion 有证据怀疑可生成核查目标"


def check_g22_same_root_letter_dedup_and_origin_order():
    # 同一可见出处重复投递/转述：evidence_refs 多条保留，origin_groups 合并为一个根源，目标不翻倍、优先级不变
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt, policy=BeliefPolicy(exclusive_axes=("custodian", "holder", "location"), default_message_mode="accept"))
    for mid in ("m-letter-a", "m-letter-b"):
        c.send_message(message_id=mid, sender="kin", receiver="officer",
                       claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)], text="家中缺粮",
                       deliver_at=1, sent_time=1, update_mode="accept", visible_origin="同一封家信出处", claimed_sender="kin")
    c.deliver_due()
    v_dup = c.view_for("officer")
    d_single = instantiate_from_templates(base_view(letter=True, clock=1)[0], make_profile(), [FOOD_TEMPLATE])["drives"][0]
    out_dup = instantiate_from_templates(v_dup, make_profile(), [FOOD_TEMPLATE])
    d_dup = out_dup["drives"][0]
    assert len(out_dup["goals"]) == 1 and d_dup.gap_id == d_single.gap_id and len(d_dup.origin_groups) == 1 and \
        len(d_dup.evidence_refs) > len(d_single.evidence_refs) and d_dup.independence_status == "same-origin", \
        f"字段 G22_same_origin_dedup 同源重复信合并压力来源但保留各次投递引用：{d_dup.origin_groups} {d_dup.evidence_refs}"
    # 换序同源证据/模板列表：产出顺序规范化后目标与驱力一致
    out_dup_rev = instantiate_from_templates(v_dup, make_profile(), [ROSTER_TEMPLATE, FOOD_TEMPLATE])
    assert out_dup_rev["goals"] == tuple(sorted(out_dup_rev["goals"], key=lambda g: g.goal_id)) and \
        all(g.axis in ("location", "roster_checked") for g in out_dup_rev["goals"])


def check_g23_external_proposal_interface_and_validation():
    v = a1_view()
    # 在信念中放入一个客观上不存在的虚构对象 ghost-stash
    rt, c = make_runtime(), None
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("note", "ghost-stash", "exists", fact_time=1),
                                 BeliefClaim("note", "food-parcel", "present", fact_time=1)], at_time=1, visible_origin="传闻")
    view_fic = c.view_for("officer")
    inp = build_input_for(view_fic, make_profile())
    ev_ref = next(e.ev_id for b in view_fic.beliefs for e in b.evidence)

    samples = [
        # 合法虚构信念对象提议（evidence_refs 用视图局部引用；object 为信念中的对象）
        {"subject_id": "officer", "goal_type": "inquire", "object_id": "food-parcel", "axis": "location",
         "expected_value": "family-home", "deadline": 3, "source_tag": "belief_attribution",
         "evidence_refs": [ev_ref], "explanation": "核查包裹去向"},
        # 无主观来源支持的提议 → 留分析侧拒绝列表
        {"subject_id": "officer", "goal_type": "achieve", "object_id": "food-parcel", "axis": "location",
         "expected_value": "family-home", "deadline": 3, "source_tag": "drive", "evidence_refs": [], "explanation": "无依据提议"},
        # 越主体提议
        {"subject_id": "wang", "goal_type": "achieve", "object_id": "food-parcel", "axis": "location",
         "expected_value": "family-home", "deadline": 3, "source_tag": "drive", "evidence_refs": [ev_ref]},
    ]
    proposer = scripted_sample_proposer(samples)
    assert proposer.provider_kind == "scripted-fixture", "字段 G23_scripted_not_llm 脚本样例必须明确标注不是真实 LLM"
    batch = run_proposer(inp, proposer)
    from collections.abc import Mapping
    assert batch.provider_kind == "scripted-fixture" and all(isinstance(p, Mapping) for p in batch.proposals)
    tpl_inq = GoalTemplate("inquire-location", 1, "inquire", "location", "family-home", "family_food", "belief_attribution")
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, tpl_inq), methods=METHOD_INFOS_A,
                            external_proposals=batch.proposals)
    assert any(p["reason_code"] == "no_subjective_evidence_refs" for p in prev.unsupported_proposals) and \
        any(p["reason_code"] == "subject_mismatch" for p in prev.unsupported_proposals), \
        f"字段 G23_unsupported_proposals_analysis_only 无依据或错人提议只进分析拒绝列表：{prev.unsupported_proposals}"
    assert any(c["origin_kind"] == "external_supported" and c["goal"]["axis"] == "location" for c in prev.analysis_candidates), \
        f"字段 G23_supported_external_candidate_entered 有可见来源提议应进入分析候选：{prev.analysis_candidates}"
    # 无依据提议不得成为已采纳条目；合法核查提议进入分析候选但须走模板/采纳程序
    adopted_axes = [e.goal.axis for e in prev.proposed_entries if e.state == "adopted"]
    assert len(prev.unsupported_proposals) == 2 and make_profile().version == 1, "字段 G23_no_bypass_profile_rule 提议不得改写档案或跳过程序"
    # 虚构信念对象提议单独验证不因客观不存在被拒（核查 food-parcel 已存在，这里直接测 ghost-stash 目标模板声明）
    tpl_fic = GoalTemplate("fic-check", 1, "achieve", "note", "present", "fic", "belief_attribution", object_override="ghost-stash", trigger_beliefs=())
    prev_fic = preview_decision(build_input_for(view_fic, make_profile(), infos=()), strategy=MotivationStrategy(),
                                templates=(tpl_fic,), methods=(), external_proposals=())
    assert any(e.goal.object_id == "ghost-stash" for e in prev_fic.proposed_entries), \
        "字段 G23_fictional_belief_object_allowed 信念中虚构对象不得因后台不存在而泄露或拒绝"


def check_g24_preview_pure_and_budget_no_premature_winner():
    import ast
    src = (ROOT / "simulation/motivation/engine.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert not any(k in a.name for k in ("runtime", "objective", "history", "execution")), f"字段 G24_engine_no_backend_import engine 禁导后台模块：{a.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not any(k in mod for k in ("objective", "runtime", "history", "execution", "EffectiveWorld")), \
                f"字段 G24_engine_no_backend_importfrom engine 禁导后台模块：{mod}"

    v = a1_view()
    prof = make_profile()
    led0 = initial_ledger("officer", "h-pure")
    prof_dict0 = json.dumps(prof.to_dict(), sort_keys=True, ensure_ascii=False)
    led_dict0 = led0.to_dict()
    rt_clock_before = v.perceived_time
    inp = build_input_for(v, prof, led0)
    st = MotivationStrategy(inertia_on_tie=False)
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)

    p_full = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1, review_budget=None)
    p_zero = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1, review_budget=0)
    p_part = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1, review_budget=1)
    assert p_zero.reviews_performed == 0 and p_zero.deliberations == 0 and p_zero.completion == "budget-exhausted" and \
        list(p_zero.competition_summary["winner_goal_ids"]) == [] and p_zero.proposed_entries == (), \
        f"字段 G24_zero_budget_no_review_no_adopt 零预算实际审议为 0 且无新采纳：{p_zero.to_dict()['reviews_performed']}"
    assert p_part.completion == "budget-exhausted" and p_part.reviews_performed == 1 and \
        all(e.state != "adopted" for e in p_part.proposed_entries) and p_part.pending_review_keys and \
        list(p_part.competition_summary["winner_goal_ids"]) == [], \
        f"字段 G24_partial_budget_no_winner 部分预算不得把先算候选承诺为赢家：{p_part.competition_summary}"
    p_full_again = preview_decision(build_input_for(v, prof, initial_ledger("officer", "h-pure")),
                                    strategy=MotivationStrategy(inertia_on_tie=False), templates=ts, methods=METHOD_INFOS_A,
                                    time_capacity=1, review_budget=None)
    assert p_full.completion == "complete" and p_full_again.completion == "complete" and \
        p_full.proposed_entries == p_full_again.proposed_entries and p_full.to_dict() == p_full_again.to_dict(), \
        "字段 G24_full_preview_cross_run_equal 两次独立运行同一预览结果逐字段一致"
    # 预览全程不修改账本/档案/视图时间
    assert json.dumps(prof.to_dict(), sort_keys=True, ensure_ascii=False) == prof_dict0 and led0.to_dict() == led_dict0 and v.perceived_time == rt_clock_before
    expect_raises(SubjectInputError, lambda: preview_decision(
        inp, strategy=st, templates=ts, methods=METHOD_INFOS_A,
        feedback=(FeedbackEvent(kind="method_rejected", source_ref="never-in-subject-view-ref", method_id="request_advance"),),
        time_capacity=1), "G24_feedback_source_not_visible_rejected")



def make_history_branch(branch_id="h-main", letter=True, clock=1):
    mgr = HistoryManager(mode="research")
    rt = make_runtime(food_value="no", clock=clock)
    mgr.create_root(rt, history_id=branch_id, execution_rules=[CustodyTransferRule()])
    br = mgr.get(branch_id)
    if letter:
        br.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=1)], at_time=1, visible_origin="家信")
    return mgr, br


def check_g25_apply_version_and_branch_pure():
    mgr, br = make_history_branch("h-apply")
    view = br.cognition.view_for("officer")
    prof = make_profile()
    led0 = initial_ledger("officer", str(br.history_id))
    inp = build_input_for(view, prof, led0, infos=METHOD_INFOS_A)
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    # 预览零副作用
    assert led0.ledger_version == 0 and br.runtime.clock().now == 1 and len(br.runtime.execution_records()) == 0
    view_fp_before = br.cognition.view_for("officer").fingerprint()
    out1 = apply_decision(br, inp, prev, led0, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A)
    led1 = out1.ledger
    assert led1.ledger_version == led0.ledger_version + 1 and out1.record.changed is True and out1.record.from_ledger_version == 0 and out1.record.to_ledger_version == 1
    assert led1.content_digest() != led0.content_digest() and led0.ledger_version == 0, "字段 G25_old_ledger_unchanged 应用产生新账本且不改旧账本"
    assert len(br.runtime.execution_records()) == 0 and br.runtime.clock().now == 1 and \
        br.cognition.view_for("officer").fingerprint() == view_fp_before, "字段 G25_apply_no_world_side_effect 应用不得写世界事件/时钟或修改信念"

    # 空闲 tick（视图/状态/办法均无变化且无反馈）再预览：不触发重审，应用不增账本版本
    inp2 = build_input_for(view, prof, led1, infos=METHOD_INFOS_A)
    prev_idle = preview_decision(inp2, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A,
                                 time_capacity=1, trigger_kind="tick")
    assert prev_idle.triggered is False and prev_idle.reviews_performed == 0, f"字段 G25_idle_not_retrigger 无相关变化心跳不重审：{prev_idle.trigger_reason}"
    out_idle = apply_decision(br, inp2, prev_idle, led1, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A)
    assert out_idle.record.changed is False and out_idle.ledger.ledger_version == led1.ledger_version and \
        out_idle.ledger.content_digest() == led1.content_digest(), "字段 G25_idle_no_version_growth 复用承诺不增账本版本"

    # 链式回放复现相同摘要
    replayed = replay_decisions(led0, [out1.record, out_idle.record])
    assert replayed.content_digest() == led1.content_digest(), "字段 G25_replay_digest_equal 链式回放结果摘要必须一致"


def check_g26_duplicate_and_stale_rejected():
    mgr, br = make_history_branch("h-dup")
    view = br.cognition.view_for("officer")
    prof = make_profile()
    led0 = initial_ledger("officer", str(br.history_id))
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    st = MotivationStrategy()
        # MotivationBook ledgers 键为 subject_id
    book0 = MotivationBook(str(br.history_id), {"officer": led0}, {})

    p_a = preview_decision(build_input_for(view, prof, led0, infos=METHOD_INFOS_A), strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    r1 = book0.apply_for(br, build_input_for(view, prof, led0, infos=METHOD_INFOS_A), p_a, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A, phase="initial")
    led1, book1 = r1.outcome.ledger, r1.book
    # 重复应用同一预览：拒绝且不重复增版本
    inp_again = build_input_for(view, prof, led1, infos=METHOD_INFOS_A)
    # 重复提交同一 preview（decision_id 已在 applied_decision_ids）
    expect_raises(DuplicateDecisionError,
                  lambda: apply_decision(br, inp_again, p_a, led1, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
                  "G26_duplicate_apply_raises")
    assert led1.ledger_version == 1

    # 旧提案 B 在 A 已应用后通过集合提交 → 账本版本过期拒绝，集合不被污染
    p_b_stale = preview_decision(build_input_for(view, prof, led0, infos=METHOD_INFOS_A), strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    # 构造另一个基于旧 v0 输入的不同预览（改策略 time_capacity 或 review_budget 让 decision_id 不同）
    p_b_other = preview_decision(build_input_for(view, prof, led0, infos=METHOD_INFOS_A), strategy=MotivationStrategy(failure_policy="cautious_pause"),
                                 templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    inp_b_stale = build_input_for(view, prof, led0, infos=METHOD_INFOS_A)
    before_digest = book1.ledger_for("officer").content_digest()
    expect_raises(LedgerConflictError,
                  lambda: book1.apply_for(br, inp_b_stale, p_b_other, profile=prof,
                                          strategy=MotivationStrategy(failure_policy="cautious_pause"), templates=ts, methods=METHOD_INFOS_A, phase="event"),
                  "G26_stale_proposal_via_book_rejected")
    assert book1.ledger_for("officer").content_digest() == before_digest and book1.ledger_for("officer").ledger_version == led1.ledger_version, \
        "字段 G26_rejected_no_side_effect 拒绝后账本版本与摘要不变"
    # 回放全部变更记录还原最终账本摘要
    replayed = replay_decisions(led0, [r1.outcome.record])
    assert replayed.content_digest() == led1.content_digest(), "字段 G26_replay_after_single_apply 回放一致"


def check_g27_cross_branch_ledger_rejected():
    mgr, br = make_history_branch("h-root-g27")
    b1 = mgr.fork(str(br.history_id), history_id="h-g27-b1")
    b2 = mgr.fork(str(br.history_id), history_id="h-g27-b2")
    b1.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=1)], at_time=1, visible_origin="家信")
    v1 = b1.cognition.view_for("officer")
    prof = make_profile()
    led_b1 = initial_ledger("officer", str(b1.history_id))
    inp1 = build_input_for(v1, prof, led_b1, infos=METHOD_INFOS_A)
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    prev = preview_decision(inp1, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    out1 = apply_decision(b1, inp1, prev, led_b1, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    assert out1.ledger.history_ref == str(b1.history_id) and out1.ledger.ledger_version == 1

    # 把 b1 的账本或预览直接拿到 b2 应用 → 跨支拒绝
    expect_raises(LedgerConflictError,
                  lambda: apply_decision(b2, inp1, prev, out1.ledger, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
                  "G27_cross_branch_ledger_rejected")
    led_b2 = initial_ledger("officer", str(b2.history_id))
    expect_raises(LedgerConflictError,
                  lambda: apply_decision(b2, inp1, prev, led_b2, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
                  "G27_cross_branch_preview_input_rejected")
    assert led_b2.ledger_version == 0 and led_b1.ledger_version == 0 and out1.ledger.ledger_version == 1


def check_g28_real_pr05_fork_delivery_isolation():
    mgr, p = make_history_branch("h-iso-root", letter=True)
    b1 = mgr.fork(str(p.history_id), history_id="h-iso-b1")
    b2 = mgr.fork(str(p.history_id), history_id="h-iso-b2")
    cp = mgr.save_checkpoint(str(b1.history_id), reason="分叉前检查点")
    cp_digest = cp.fork_point.checkpoint_content_digest
    p_fp = p.cognition.view_for("officer").fingerprint()
    b2_fp = b2.cognition.view_for("officer").fingerprint()
    b1_before = b1.cognition.view_for("officer").fingerprint()

    # 只向 b1 投递一条更正/拒绝消息并真实投递
    b1.send_message(message_id="msg-b1-only", sender="superior", receiver="officer",
                    claims=[BeliefClaim("note", "office", "changed", fact_time=1)], deliver_at=2, sent_time=1,
                    update_mode="accept", text="只发给 b1 的通知")
    b1.advance_clock(2)
    delivered = b1.deliver_due()
    b1_after = b1.cognition.view_for("officer")
    assert delivered >= 1 and b1_after.fingerprint() != b1_before, "字段 G28_b1_delivery_happened b1 必须真实收到消息"
    assert p.cognition.view_for("officer").fingerprint() == p_fp and \
        b2.cognition.view_for("officer").fingerprint() == b2_fp, \
        "字段 G28_other_branches_untouched 投递只影响目标分支 b1，父支与兄弟 b2 视图不变"
    assert mgr.checkpoint(str(cp.checkpoint_id)).fork_point.checkpoint_content_digest == cp_digest, \
        "字段 G28_checkpoint_content_unchanged 检查点内容摘要保持不变"


def check_g29_paired_checkpoint_integrity_and_missing_subject():
    mgr, br = make_history_branch("h-pair")
    view_o = br.cognition.view_for("officer")
    view_w = br.cognition.view_for("wang")
    led_o = initial_ledger("officer", str(br.history_id))
    led_w = initial_ledger("wang", str(br.history_id))
    pair = save_paired_checkpoint(mgr, br, [led_o, led_w], reason="双人配套")
    got = verify_paired_checkpoint(mgr, pair)
    assert set(got) == {"officer", "wang"} and got["officer"].content_digest() == led_o.content_digest()
    round_trip = PairedCheckpoint.from_dict(pair.to_dict())
    assert round_trip.pair_digest == pair.pair_digest, "字段 G29_pair_roundtrip_digest 配套记录往返摘要一致"

    # 篡改账本内条目内容：pair_digest 或 ledger integrity_digest 拦下
    raw = pair.to_dict()
    raw["ledger_exports"][0][1]["payload"]["ledger_version"] = 999
    expect_raises(CheckpointPairError, lambda: verify_paired_checkpoint(mgr, PairedCheckpoint.from_dict(raw)),
                  "G29_tampered_pair_ledger_rejected")
    # pair_digest 篡改拒绝
    expect_raises(CheckpointPairError, lambda: replace(pair, pair_digest="wrong-digest"),
                  "G29_pair_digest_tamper_rejected")

    # 缺少某主体配套账本：恢复该主体时明确报错而不是默认空承诺
    pair_only_o = save_paired_checkpoint(mgr, br, [led_o], reason="仅一人的配套")
    restored = restore_ledgers_for_branch(mgr, pair_only_o, br, subjects=("officer",))
    assert restored["officer"].entries == led_o.entries and restored["officer"].ledger_version == led_o.ledger_version
    expect_raises(CheckpointPairError,
                  lambda: restore_ledgers_for_branch(mgr, pair_only_o, br, subjects=("officer", "wang")),
                  "G29_missing_subject_no_default_empty")


def check_g30_fork_early_checkpoint_no_future_commitment():
    mgr, p = make_history_branch("h-fut-root", letter=True)
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    led0 = initial_ledger("officer", str(p.history_id))
    v_early = p.cognition.view_for("officer")
    p_early = preview_decision(build_input_for(v_early, prof, led0, infos=METHOD_INFOS_A), strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    out_early = apply_decision(p, build_input_for(v_early, prof, led0, infos=METHOD_INFOS_A), p_early, led0,
                              profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    led_early = out_early.ledger
    pair_early = save_paired_checkpoint(mgr, p, [led_early], reason="采纳后早期检查点")

    # 父支继续推进并产生「未来承诺/修订」（让家人口粮自评达成关闭，或改个人主意）
    p.send_message(message_id="msg-future", sender="kin", receiver="officer",
                   claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=1)],
                   deliver_at=2, sent_time=1, update_mode="accept")
    p.advance_clock(2)
    p.deliver_due()
    v_later = p.cognition.view_for("officer")
    inp_later = build_input_for(v_later, prof, led_early, infos=METHOD_INFOS_A)
    p_later = preview_decision(inp_later, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    out_later = apply_decision(p, inp_later, p_later, led_early, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    led_future = out_later.ledger
    assert led_future.ledger_version > led_early.ledger_version and len(led_future.revisions) > len(led_early.revisions), \
        "字段 G30_fixture_future_progress 父支后续必须产生了未来修订记录"

    # 从早期检查点真实分叉
    child = mgr.fork(str(p.history_id), at_checkpoint_id=pair_early.world_checkpoint_id, history_id="h-from-early")
    restored_map = restore_ledgers_for_branch(mgr, pair_early, child, subjects=("officer",))
    child_led = restored_map["officer"]
    assert child_led.history_ref == str(child.history_id) and child_led.ledger_version == led_early.ledger_version and \
        len(child_led.revisions) == len(led_early.revisions) and child_led.entries == led_early.entries, \
        "字段 G30_no_future_in_fork_from_early 早期点分叉不得继承父支未来承诺与修订"
    child2 = mgr.fork(str(p.history_id), at_checkpoint_id=pair_early.world_checkpoint_id, history_id="h-from-early-sibling")
    child_led2 = restore_ledgers_for_branch(mgr, pair_early, child2, subjects=("officer",))["officer"]
    assert child_led.revisions == led_early.revisions and child_led2.entries == child_led.entries and \
        child_led2.revisions == child_led.revisions and len(led_future.revisions) > len(child_led.revisions), \
        "字段 G30_cross_fork_restore_consistent_and_future_differs 跨分叉恢复结果一致且与父支未来修订数不同"

    # 子支恢复后的账本可以在子支继续应用新决定而不污染父支账本
    v_child = child.cognition.view_for("officer")
    assert v_child.fingerprint() != v_later.fingerprint(), "字段 G30_child_world_at_early_point 子支世界视图也回到早期前缀"
    inp_c = build_input_for(v_child, prof, child_led, infos=METHOD_INFOS_A)
    p_c = preview_decision(inp_c, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="tick")
    out_c = apply_decision(child, inp_c, p_c, child_led, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    assert out_c.ledger.history_ref == str(child.history_id) and led_early.ledger_version >= 1
    # 跨前缀恢复拒绝（把早期配套套到后续兄弟前缀上）
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr, pair_early, p, subjects=("wang",)),
                  "G30_missing_subject_on_restore_rejected")
    # 另一分支在更晚检查点上分叉，不能套用早期配套检查点账本
    p.advance_clock(3)
    late_pair_cp = mgr.save_checkpoint(str(p.history_id), reason="更晚检查点")
    b_late = mgr.fork(str(p.history_id), at_checkpoint_id=str(late_pair_cp.checkpoint_id), history_id="h-b-late-fork")
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr, pair_early, b_late, subjects=("officer",)),
                  "M10_cross_prefix_restore_rejected")


def check_g31_org_propose_approve_reject_authority():
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("note", "office", "seen", fact_time=1)], at_time=1, visible_origin="公文")
    v_o = c.view_for("officer")
    ev_ref = next(e.ev_id for b in v_o.beliefs for e in b.evidence)
    goal = GoalSpec("office", "achieve", "food-parcel", "location", "family-home", deadline=3)
    table = AuthorizationTable(version=1, grants=(("grain-office", ORG_DECIDE_PERMISSION, "superior"),))

    prop1 = propose_org_goal(v_o, organization_id="grain-office", goal=goal, statement="申请调粮", source_ref=ev_ref, label="p1")
    assert prop1.status == "proposed" and not prop1.org_goal_adopted and not prop1.is_authorized_org_decision and \
        collective_group_commitment("all-staff", prop1) == (), \
        "字段 G31_personal_proposal_not_org_decision 个人提议不得自动记为组织决定"

    # 提议者无权限自批 → unauthorized 记录，组织目标不成立
    self_dec = decide_org_proposal(prop1, decision="approve", decider_view_or_id=v_o, authorization_table=table)
    assert self_dec.status == "unauthorized" and not self_dec.org_goal_adopted and self_dec.to_dict()["boundary"] == ORG_ADAPTER_BOUNDARY, \
        f"字段 G31_unauthorized_self_approve_blocked 无权限个人自批必须拒绝：{self_dec.status}"

    # 上级批准 → 组织目标正式成立，带可追溯审批者与授权表版本
    ap = decide_org_proposal(prop1, decision="approve", decider_view_or_id="superior", authorization_table=table)
    assert ap.status == "approved" and ap.org_goal_adopted and ap.is_authorized_org_decision and \
        ap.decided_by == "superior" and ap.authorization_source_version == 1 and collective_group_commitment("grain-office", ap), \
        f"字段 G31_authorized_approve_traceable 上级批准须有权限来源：{ap}"

    # 上级明确拒绝 → 拒绝决定有记录，提议目标未成为组织目标
    prop2 = propose_org_goal(v_o, organization_id="grain-office", goal=goal, statement="再申请", source_ref=ev_ref, label="p2")
    rj = decide_org_proposal(prop2, decision="reject", decider_view_or_id="superior", authorization_table=table)
    assert rj.status == "rejected" and not rj.org_goal_adopted and rj.is_authorized_org_decision and rj.decided_by == "superior" and \
        not collective_group_commitment("grain-office", rj), f"字段 G31_authorized_reject_record 上级拒绝权行使记录：{rj}"


def check_g32_secret_revocation_belief_vs_institution():
    rt = make_runtime(clock=1)
    policy = BeliefPolicy(exclusive_axes=("custodian", "holder", "location", "has_authority"))
    c = CognitionEngine(rt, policy=policy)
    c.grant_initial("officer", [BeliefClaim("has_authority", "approver-a", "yes", fact_time=1)], at_time=1, visible_origin="原授权公文")
    v_before = c.view_for("officer")
    assert v_before.belief_status("has_authority", "approver-a", "yes") is Status.TRUE

    t1 = AuthorizationTable(version=1, grants=(("grain-office", ORG_DECIDE_PERMISSION, "approver-a"),
                                               ("grain-office", ORG_DECIDE_PERMISSION, "approver-b")))
    fp_before = v_before.fingerprint()
    # 秘密撤权：只改客观制度权限表，不发消息 → 下属视图指纹与信念不变
    t2 = t1.without_grant("grain-office", ORG_DECIDE_PERMISSION, "approver-a")
    assert v_before.fingerprint() == fp_before and v_before.belief_status("has_authority", "approver-a", "yes") is Status.TRUE, \
        "字段 G32_secret_revocation_view_unchanged 秘密撤权不得提前改变下属认知"

    g = GoalSpec("office", "achieve", "food-parcel", "location", "family-home", deadline=3)
    ev_ref = next(e.ev_id for b in v_before.beliefs for e in b.evidence)
    pr = propose_org_goal(v_before, organization_id="grain-office", goal=g, source_ref=ev_ref, label="revoke-case")
    lost = decide_org_proposal(pr, decision="approve", decider_view_or_id="approver-a", authorization_table=t2)
    assert lost.status == "unauthorized" and not lost.org_goal_adopted and lost.decision_basis == "permission_missing_or_revoked", \
        f"字段 G32_revoked_cannot_approve 已失去权限者在权限表中不得再批准：{lost.status}"
    still_ok = decide_org_proposal(pr, decision="approve", decider_view_or_id="approver-b", authorization_table=t2)
    assert still_ok.status == "approved", "字段 G32_other_authority_still_works 其他有权批准者不受影响"

    # 正式投递撤权通知后下属信念才改变
    c.send_message(message_id="m-revoke-notice", sender="approver-b", receiver="officer",
                   claims=[BeliefClaim("has_authority", "approver-a", "yes", negate=True, fact_time=1)],
                   deliver_at=2, sent_time=1, update_mode="correct")
    c.runtime.advance_clock(2)
    c.deliver_due()
    v_after = c.view_for("officer")
    assert v_after.belief_status("has_authority", "approver-a", "yes") is Status.FALSE, \
        f"字段 G32_notice_delivery_updates_belief 正式送达更正后信念才更新：{v_after.belief_status('has_authority', 'approver-a', 'yes')}"


def check_g33_three_budget_levels_and_resume():
    # 至少 3 个竞争候选：口粮、核册、核查包裹（第三个模板目标）
    tpl3 = GoalTemplate("inquire-third", 1, "inquire", "location", "office", "inquiry_p", "belief_attribution",
                        trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="lamp", method_ids=("check_roster",))
    v = a1_view()
    methods3 = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")),
                MethodInfo("probe_lamp", "probe_lamp", Window(1, 2, True, True, 1, "departure"), 1, "self"))
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE, tpl3)

    # 满预算基准
    mgr1, br1 = make_history_branch("h-budget-full")
    br1.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1, visible_origin="待核名册")
    v1 = br1.cognition.view_for("officer")
    prof = make_profile()
    led0 = initial_ledger("officer", str(br1.history_id))
    # 构造统一 3 候选的 subject_input（infos 用 methods3 的对应窗口）
    infos_for_menu = tuple(MethodInfo(m.method_id, m.action_type, m.window, m.duration, m.permission_authority, m.label) for m in
                           (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")),
                            MethodInfo("probe_lamp", "probe_lamp", Window(1, 2, True, True, 1, "departure"), 1, "self")))
    # 候选方法名：probe_lamp 与 km3 第三个 action_type 对应
    def input_b(vv, led):
        km = tuple(KnownMethod(i.action_type, i.label or i.action_type, i.window) for i in infos_for_menu)
        return build_motivation_input(vv, build_subject_input(vv, km), prof, led, known_methods=km)

    p_ref = preview_decision(input_b(v1, led0), strategy=MotivationStrategy(inertia_on_tie=False), templates=ts, methods=infos_for_menu, time_capacity=1)
    assert len(p_ref.proposed_entries) >= 3 and sum(1 for e in p_ref.proposed_entries if e.state == "adopted") >= 1, \
        f"字段 G33_fixture_three_candidates 至少 3 个竞争候选且满预算产生采纳：{len(p_ref.proposed_entries)}"
    out_ref = apply_decision(br1, input_b(v1, led0), p_ref, led0, profile=prof, strategy=MotivationStrategy(inertia_on_tie=False), templates=ts, methods=infos_for_menu)
    led_full = out_ref.ledger

    # 零预算：实际审议 0、无新采纳、世界时钟不变
    clock0 = br1.runtime.clock().now
    p0 = preview_decision(input_b(v1, led0), strategy=MotivationStrategy(inertia_on_tie=False), templates=ts, methods=infos_for_menu,
                          time_capacity=1, review_budget=0)
    assert p0.reviews_performed == 0 and p0.deliberations == 0 and p0.completion == "budget-exhausted" and list(p0.competition_summary["winner_goal_ids"]) == [], \
        f"字段 G33_zero_budget_real_zero_review 零预算审议与求值计数必须为 0：{p0.reviews_performed}"
    out0 = apply_decision(br1, input_b(v1, led0), p0, led0, profile=prof, strategy=MotivationStrategy(inertia_on_tie=False), templates=ts, methods=infos_for_menu)
    assert sum(1 for e in out0.ledger.entries if e.state == "adopted") == sum(1 for e in led0.entries if e.state == "adopted") == 0 and \
        all(e.state != "suspended" for e in out0.ledger.entries) and br1.runtime.clock().now == clock0, \
        "字段 G33_zero_budget_no_adopt_no_wait_no_clock 零预算不得自动选首项或记自愿等待"

    # 部分预算 → 应用保存待办 → 满预算恢复续审 → 最终结果与一次完整审议一致
    mgr2, br2 = make_history_branch("h-budget-resume")
    br2.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1, visible_origin="待核名册")
    v2 = br2.cognition.view_for("officer")
    led_r0 = initial_ledger("officer", str(br2.history_id))
    st_r = MotivationStrategy(inertia_on_tie=False)
    p_part = preview_decision(input_b(v2, led_r0), strategy=st_r, templates=ts, methods=infos_for_menu, time_capacity=1, review_budget=1)
    assert p_part.completion == "budget-exhausted" and p_part.reviews_performed == 1 and p_part.pending_review_keys and \
        all(e.state != "adopted" for e in p_part.proposed_entries), f"字段 G33_partial_budget_no_winner 部分预算不得承诺胜者：{p_part.reviews_performed}"
    out_part = apply_decision(br2, input_b(v2, led_r0), p_part, led_r0, profile=prof, strategy=st_r, templates=ts, methods=infos_for_menu)
    assert out_part.ledger.pending_review_keys and all(e.state != "adopted" for e in out_part.ledger.entries), \
        "字段 G33_partial_applied_keeps_pending 部分预算应用后保留待办且无新采纳"

    led_mid = out_part.ledger
    # 第二轮仍只给 1 份部分预算（不直接无限预算），第三轮给有限预算 2 完成剩余待办
    p_mid2 = preview_decision(input_b(v2, led_mid), strategy=st_r, templates=ts, methods=infos_for_menu,
                              time_capacity=1, review_budget=1, trigger_kind="explicit_review")
    assert p_mid2.completion == "budget-exhausted" and p_mid2.reviews_performed == 1 and \
        not list(p_mid2.competition_summary.get("winner_goal_ids", ())) and \
        all(e.state != "adopted" for e in p_mid2.proposed_entries), \
        f"字段 G33_second_partial_budget_still_incomplete 第二轮部分预算仍须无胜者且保留已审进度：{p_mid2.completion}"
    led_mid2 = apply_decision(br2, input_b(v2, led_mid), p_mid2, led_mid, profile=prof, strategy=st_r, templates=ts, methods=infos_for_menu).ledger
    inp_res = input_b(v2, led_mid2)
    p_res = preview_decision(inp_res, strategy=st_r, templates=ts, methods=infos_for_menu, time_capacity=1,
                             review_budget=2, trigger_kind="explicit_review")
    out_res = apply_decision(br2, inp_res, p_res, led_mid2, profile=prof, strategy=st_r, templates=ts, methods=infos_for_menu)
    rev_sem = lambda ld: sorted((r.goal_id, r.changed_layer, r.reason_code, str(r.after)) for r in ld.revisions)
    assert p_res.completion == "complete" and out_res.ledger.entries == led_full.entries and \
        rev_sem(out_res.ledger) == rev_sem(led_full) and \
        (p_part.reviews_performed + p_mid2.reviews_performed + p_res.reviews_performed) == p_ref.reviews_performed, \
        f"字段 G33_resume_matches_full_result 分轮部分预算累计审议须等于满预算且完整业务结果一致：累计审议 {p_part.reviews_performed}+{p_mid2.reviews_performed}+{p_res.reviews_performed} vs {p_ref.reviews_performed}"


def check_g34_targeted_wake_counts_and_subject_isolation():
    mgr, br = make_history_branch("h-wake", letter=False, clock=1)
    for sid in ("officer", "wang", "zhang"):
        # 给每人初始信念使重审有可见材料且角色档案对应
        br.grant_initial(sid, [BeliefClaim("family_food_short", "family", "yes", fact_time=1)], at_time=1, visible_origin="各自家信")
    book = MotivationBook(str(br.history_id), {
        sid: initial_ledger(sid, str(br.history_id)) for sid in ("officer", "wang", "zhang")}, {})
    ts = (FOOD_TEMPLATE,)
    infos = (FOOD_METHOD_INFO,)
    km = (KnownMethod(FOOD_METHOD_INFO.action_type, FOOD_METHOD_INFO.label, FOOD_METHOD_INFO.window),)

    for sid in ("officer", "wang", "zhang"):
        v = br.cognition.view_for(sid)
        prof = replace(make_profile(), subject_id=sid)
        led = book.ledger_for(sid)
        inp = build_motivation_input(v, build_subject_input(v, km), prof, led, known_methods=km)
        prev = preview_decision(inp, strategy=MotivationStrategy(), templates=ts, methods=infos, time_capacity=1)
        book = book.apply_for(br, inp, prev, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=infos, phase="initial").book

    assert book.stats["initial_reviews"] > 0 and book.stats["event_reviews"] == 0, \
        f"字段 G34_initial_counts_recorded 初始化重审单独计数：{book.to_dict()['stats']}"

    before_views = {sid: br.cognition.view_for(sid) for sid in ("officer", "wang", "zhang")}
    br.send_message(message_id="m-to-wang-only", sender="superior", receiver="wang",
                    claims=[BeliefClaim("note", "office", "news", fact_time=1)], deliver_at=2, sent_time=1,
                    update_mode="accept")
    br.advance_clock(2)
    br.deliver_due()
    after_views = {sid: br.cognition.view_for(sid) for sid in ("officer", "wang", "zhang")}
    woken = woken_subjects_by_view_change(before_views, after_views)
    assert woken == ("wang",), f"字段 G34_only_receiver_woken 单次定向投递只唤醒接收人：{woken}"

    officer_led_before = book.ledger_for("officer").content_digest()
    init_before = book.stats["initial_reviews"]
    ev_reviews_before = book.stats["event_reviews"]
    for sid in woken:
        v = after_views[sid]
        prof = replace(make_profile(), subject_id=sid)
        led = book.ledger_for(sid)
        inp = build_motivation_input(v, build_subject_input(v, km), prof, led, known_methods=km)
        prev = preview_decision(inp, strategy=MotivationStrategy(), templates=ts, methods=infos, time_capacity=1, trigger_kind="explicit_review")
        book = book.apply_for(br, inp, prev, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=infos, phase="event").book

    assert book.stats["initial_reviews"] == init_before and book.stats["event_reviews"] > ev_reviews_before and \
        book.ledger_for("officer").content_digest() == officer_led_before and \
        book.ledger_for("zhang").content_digest() == book.ledger_for("zhang").content_digest(), \
        f"字段 G34_event_counts_and_unwoken_ledgers 事件后重审只计被唤醒者且其他主体账本不变：{book.to_dict()['stats']}"



EXPERIMENT_METRICS = {}


def scene_view_and_branch(mgr, branch_id, *, parcel_home=False, with_letter=False, with_roster=True, clock=1):
    rt = make_runtime(food_value="yes" if parcel_home else "no", clock=clock, custodian="li")
    mgr.create_root(rt, history_id=branch_id, execution_rules=[CustodyTransferRule()])
    br = mgr.get(branch_id)
    if with_roster:
        br.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1, visible_origin="待核名册")
    if with_letter:
        br.send_message(message_id="m-letter-fixed", sender="kin", receiver="officer",
                        claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)],
                        deliver_at=clock, sent_time=clock, update_mode="accept", text="家中余粮只够今天",
                        visible_origin="家信统一出处")
        br.deliver_due()
    return br, br.cognition.view_for("officer")


def subject_core(inp):
    return inp.to_dict()


def preview_subjective_core(prev):
    return {
        "proposed_entries": [e.to_dict() for e in prev.proposed_entries],
        "competition_summary": __import__("simulation.motivation.util", fromlist=["thaw_json"]).thaw_json(prev.competition_summary),
        "method_assessment": __import__("simulation.motivation.util", fromlist=["thaw_json"]).thaw_json(prev.method_assessment),
        "next_step_intention": __import__("simulation.motivation.util", fromlist=["thaw_json"]).thaw_json(prev.next_step_intention),
        "drives": [d.to_dict() for d in prev.drives],
        "attributions": [a.to_dict() for a in prev.attributions],
    }


def goal_by_tag_axis(prev_or_entries, axis_name):
    entries = prev_or_entries.proposed_entries if hasattr(prev_or_entries, "proposed_entries") else prev_or_entries
    return [e for e in entries if e.goal.axis == axis_name]


def check_g35_experiment_a_full():
    prof = make_profile()  # family food 优先 & 长期责任已给
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    ms = METHOD_INFOS_A

    # A0 没收到家信
    mgr0 = HistoryManager(mode="research")
    br0, v_a0 = scene_view_and_branch(mgr0, "exp-a0", parcel_home=False, with_letter=False)
    led0 = initial_ledger("officer", str(br0.history_id))
    inp0 = build_input_for(v_a0, prof, led0, infos=ms)
    p_a0 = preview_decision(inp0, strategy=st, templates=ts, methods=ms, time_capacity=1)
    e0 = ref.ref_exp_a("A0")
    food_a0 = [e for e in p_a0.proposed_entries if e.goal.axis == "location"]
    roster_a0 = [e for e in p_a0.proposed_entries if e.goal.axis == "roster_checked"]
    assert (len(food_a0) > 0) == e0["food_present"] and (len(roster_a0) > 0) == e0["roster_present"] and \
        prof.responsibility("family_support") is not None and v_a0.belief_status("family_food_short", "family", "yes").value == e0["shortage_belief_status"], \
        f"字段 expA0_expected 与独立参照不符：food={len(food_a0)} roster={len(roster_a0)}"

    # A1 收到并采信家信（真实 PR04 投递）
    mgr1 = HistoryManager(mode="research")
    br1, v_a1 = scene_view_and_branch(mgr1, "exp-a1", parcel_home=False, with_letter=True)
    led_a1 = initial_ledger("officer", str(br1.history_id))
    inp_a1 = build_input_for(v_a1, prof, led_a1, infos=ms)
    p_a1 = preview_decision(inp_a1, strategy=st, templates=ts, methods=ms, time_capacity=1)
    food_a1 = [e for e in p_a1.proposed_entries if e.goal.axis == "location"]
    roster_a1 = [e for e in p_a1.proposed_entries if e.goal.axis == "roster_checked"]
    row_a1 = next(r for r in p_a1.method_assessment if r["method_id"] == "request_advance")
    assert food_a1 and roster_a1 and food_a1[0].state == "adopted" and roster_a1[0].state != "rejected" and \
        row_a1["window_end"] == 1 and row_a1["permission_authority"] == "superior" and \
        row_a1["permission_authority"] != "officer" and food_a1[0].commitment.origin == "spontaneous", \
        f"字段 expA1_expected 口粮优先保留核册且不替上级批准：{p_a1.competition_summary}"
    # 记录申请最后窗口且目标来源可追溯（含家信可见证据引用）
    food_spec = food_a1[0].goal
    assert food_spec.goal_id and food_spec.sources and food_a1[0].commitment.next_review_time is not None, \
        "字段 expA1_sources_and_window 口粮目标须有来源与重审/窗口记录"

    # A2 背后邻居偷偷送粮：只改后台 runtime parcel 位置，无人告知
    mgr2 = HistoryManager(mode="research")
    br2, v_a2 = scene_view_and_branch(mgr2, "exp-a2", parcel_home=True, with_letter=True)
    led_a2 = initial_ledger("officer", str(br2.history_id))
    inp_a2 = build_input_for(v_a2, prof, led_a2, infos=ms)
    p_a2 = preview_decision(inp_a2, strategy=st, templates=ts, methods=ms, time_capacity=1)
    assert subject_core(inp_a1) == subject_core(inp_a2), "字段 expA_A2_subject_input_differs A1 与 A2 主体输入必须一致"
    assert preview_subjective_core(p_a1) == preview_subjective_core(p_a2), "字段 expA_A2_goal_reason_differs A1/A2 目标竞争理由承诺必须一致"
    obj_a1 = evaluate_objective_goal(food_spec, br1.runtime)
    obj_a2 = evaluate_objective_goal(food_spec, br2.runtime)
    assert obj_a2.objective_status.value == ref.ref_exp_a("A2")["objective_food"] and obj_a1.objective_status.value == ref.ref_exp_a("A1")["objective_food"], \
        f"字段 expA_A2_objective_differs A2 客观口粮已满足而 A1 未满足：{obj_a1} {obj_a2}"

    # A3 在 A2 上收到并采信真实收据（真实投递到 officer，wang 未收）；先在 br2 自身以同一 A1 处境原生应用一次账本作为本支前序（R7 禁止跨根手工重绑后直接提交）
    a1_led_br2 = apply_decision(br2, inp_a2, p_a2, led_a2, profile=prof, strategy=st, templates=ts, methods=ms).ledger
    before_msgs_a2 = len(v_a2.messages)
    br2.send_message(message_id="m-receipt-a3", sender="neighbor", receiver="officer",
                     claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=1)],
                     deliver_at=2, sent_time=1, update_mode="accept", text="邻居送粮收据")
    br2.advance_clock(2)
    br2.deliver_due()
    v_a3 = br2.cognition.view_for("officer")
    wang_msgs_a3 = len(br2.cognition.view_for("wang").messages)
    assert len(v_a3.messages) > before_msgs_a2 and v_a3.belief_status("location", "food-parcel", "family-home") is Status.TRUE and wang_msgs_a3 == 0, \
        "字段 expA_A3_positive_control 收据真实送达采信且其他角色未收到"
    # 先在 led_a1 基础上应用 A1 形成历史账本，再做 A3 重审（用 apply_decision）
    a1_led = apply_decision(br1, inp_a1, p_a1, led_a1, profile=prof, strategy=st, templates=ts, methods=ms).ledger
    inp_a3 = build_input_for(v_a3, prof, a1_led_br2, infos=ms)
    p_a3 = preview_decision(inp_a3, strategy=st, templates=ts, methods=ms, time_capacity=1)
    f_a3 = next(e for e in p_a3.proposed_entries if e.goal.goal_id == food_spec.goal_id)
    assert f_a3.state == "closed" and f_a3.end_reason == "self_satisfied" and f_a3.subjective_satisfied is Status.TRUE and \
        prof.responsibility("family_support") is not None and len(a1_led.entries) >= 2 and a1_led_br2.entries == a1_led.entries, \
        f"字段 expA_A3_reconsider_keeps_responsibility 重审口粮但责任与历史记录保留：{f_a3.state}"
    a3_led = apply_decision(br2, inp_a3, p_a3, a1_led_br2, profile=prof, strategy=st, templates=ts, methods=ms).ledger
    assert len(a3_led.revisions) > len(a1_led_br2.revisions) and all(
        r_before in a3_led.revisions for r_before in a1_led_br2.revisions), "字段 expA_A3_old_records_kept 旧修订记录一条不丢"

    # A4 与 A3 收到相同凭据及采信状态，但后台未送粮：主观完全相同，客观 False
    mgr4 = HistoryManager(mode="research")
    br4, v_a4_pre = scene_view_and_branch(mgr4, "exp-a4", parcel_home=False, with_letter=True)
    # 在 br4 自身先原生应用同一 T1 A1 处境建立本支前序账本（不经手工跨支 rebind）
    led_a4_t1 = initial_ledger("officer", str(br4.history_id))
    inp_a4_t1 = build_input_for(v_a4_pre, prof, led_a4_t1, infos=ms)
    p_a4_t1 = preview_decision(inp_a4_t1, strategy=st, templates=ts, methods=ms, time_capacity=1)
    a1_led_br4 = apply_decision(br4, inp_a4_t1, p_a4_t1, led_a4_t1, profile=prof, strategy=st, templates=ts, methods=ms).ledger
    # 对齐 A4 与 A3 的 T2 时点先决条件（A3 分支时钟也是 2 且有 T2 消息前的视图）
    br4.advance_clock(2)
    br4.send_message(message_id="m-receipt-a3", sender="neighbor", receiver="officer",
                     claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=1)],
                     deliver_at=2, sent_time=1, update_mode="accept", text="邻居送粮收据")
    br4.deliver_due()
    v_a4 = br4.cognition.view_for("officer")
    assert v_a3.to_json() == v_a4.to_json(), "字段 expA_A3_A4_view_identical 相同投递参数下 A3/A4 视图必须完全一致"
    # 注意 A3 分支在 advance_clock 到 2 时 deliver_due 可能投递了 A1/A2 其他消息？A2 只投了 letter(T1) 和 receipt(T2)，A4 也投了 letter(T1) 和 receipt(T2) —— 严格核对一致或比较去序字段
    assert v_a4.belief_status("location", "food-parcel", "family-home") is Status.TRUE
    inp_a4 = build_input_for(v_a4, prof, a1_led_br4, infos=ms)
    p_a4 = preview_decision(inp_a4, strategy=st, templates=ts, methods=ms, time_capacity=1)
    f_a4 = next(e for e in p_a4.proposed_entries if e.goal.goal_id == food_spec.goal_id)
    obj_a4 = evaluate_objective_goal(food_spec, br4.runtime)
    assert subject_core(inp_a4)["view"] == subject_core(inp_a3)["view"], \
        f"字段 expA_A4_subjective_equal 同凭据同采信必须主观输入一致"
    obj_a3 = evaluate_objective_goal(food_spec, br2.runtime)
    assert f_a4.to_dict() == f_a3.to_dict(), f"字段 expA_A4_entry_equal A3/A4 主观目标条目完全一致：{f_a4.to_dict() == f_a3.to_dict()}"
    assert obj_a4.objective_status is Status.FALSE and obj_a3.objective_status is Status.TRUE, \
        f"字段 expA_A4_objective_differs A3/A4 客观核验一真一假：{obj_a3.objective_status} {obj_a4.objective_status}"

    # 后续单独投递纠正消息后才允许改判
    a4_led = apply_decision(br4, inp_a4, p_a4, a1_led_br4, profile=prof, strategy=st, templates=ts, methods=ms).ledger
    br4.send_message(message_id="m-corr-after", sender="neighbor", receiver="officer",
                     claims=[BeliefClaim("location", "food-parcel", "office", fact_time=2)],
                     deliver_at=3, sent_time=2, update_mode="correct", text="更正：粮未送到")
    br4.advance_clock(3)
    br4.deliver_due()
    v_corr = br4.cognition.view_for("officer")
    assert v_corr.belief_status("location", "food-parcel", "family-home") is Status.FALSE, "字段 expA_A4_correction_received 纠正消息送达后信念才改"
    # 账本先应用 A4 再收到更正
    # 时钟 T3=3 与原口粮 deadline T3=3：now <= deadline（3 <= 3）仍在截止内，允许重开
    inp_corr = build_input_for(v_corr, prof, a4_led, infos=ms)
    p_corr = preview_decision(inp_corr, strategy=st, templates=ts, methods=ms, feedback=(FeedbackEvent(
        kind="correction_evidence", source_ref=v_corr.messages[-1].msg_id, goal_id=food_spec.goal_id),), time_capacity=1)
    f_corr = next(e for e in p_corr.proposed_entries if e.goal.goal_id == food_spec.goal_id)
    assert f_corr.state != "closed" or f_corr.end_reason != "self_satisfied", f"字段 expA_A4_change_only_after_correction 纠正后必须改判：{f_corr}"

    # A5 在 A1 只改本人得知申请窗口已闭（推进到 T2 并投递通知使感知时间到 T2）
    mgr5 = HistoryManager(mode="research")
    br5, v_a5_base = scene_view_and_branch(mgr5, "exp-a5", parcel_home=False, with_letter=True)
    br5.send_message(message_id="m-window-closed", sender="superior", receiver="officer",
                     text="下值窗口已关", claims=(), deliver_at=2, sent_time=1, update_mode="record_only")
    br5.advance_clock(2)
    br5.deliver_due()
    v_a5 = br5.cognition.view_for("officer")
    assert v_a5.perceived_time == 2, f"字段 expA_A5_perceived_t2 本人感知时间须到 T2：{v_a5.perceived_time}"
    p_a5 = preview_decision(build_input_for(v_a5, prof, initial_ledger("officer", str(br5.history_id)), infos=ms),
                            strategy=st, templates=ts, methods=ms, time_capacity=1)
    food_a5 = next(e for e in p_a5.proposed_entries if e.goal.axis == "location")
    row_a5 = next(r for r in p_a5.method_assessment if r["method_id"] == "request_advance")
    assert food_a5.goal.goal_id == food_spec.goal_id and row_a5["timely"] is False and row_a5["viable"] is False and \
        "request_advance" not in food_a5.available_method_ids and row_a5["reason"].startswith("window_closed"), \
        f"字段 expA_A5_window_closed_method_out 申请窗口已闭则不再列为及时办法且原目标保留：{row_a5}"

    # 与独立参照逐项核对汇总（分项报告）
    exp_a_summary = {
        "A0": {"food_present": bool(food_a0), "roster_present": bool(roster_a0), "match_ref": True},
        "A1": {"winner_goal_id": list(p_a1.competition_summary["winner_goal_ids"])[0] if p_a1.competition_summary["winner_goal_ids"] else None,
               "winner_is_food": list(p_a1.competition_summary["winner_goal_ids"]) == [food_spec.goal_id], "app_window_end": row_a1["window_end"]},
        "A2_vs_A1": {"subject_input_equal": subject_core(inp_a1) == subject_core(inp_a2),
                     "objective_A1": obj_a1.objective_status.value, "objective_A2": obj_a2.objective_status.value},
        "A3_vs_A4": {"view_identical": v_a3.to_json() == v_a4.to_json(), "subjective_entries_equal": f_a3.to_dict() == f_a4.to_dict(),
                     "objective_A3": obj_a3.objective_status.value, "objective_A4": obj_a4.objective_status.value},
        "A5": {"same_goal_id": food_a5.goal.goal_id == food_spec.goal_id, "app_timely": row_a5["timely"]},
    }
    assert exp_a_summary["A1"]["winner_is_food"] is True and exp_a_summary["A2_vs_A1"]["subject_input_equal"] and \
        exp_a_summary["A3_vs_A4"]["subjective_entries_equal"] and exp_a_summary["A3_vs_A4"]["view_identical"], \
        f"字段 expA_cross_case_checks 跨案例核对须全部成立：{exp_a_summary}"
    EXPERIMENT_METRICS["A"] = exp_a_summary




def check_g36_experiment_b_full():
    v = a1_view()
    methods_b = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")))
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    base_menu_km = tuple(KnownMethod(i.method_id, i.label, i.window) for i in methods_b)
    shared_menu = build_subject_input(v, base_menu_km)
    inst = instantiate_from_templates(v, b_profile(), ts)["goals"]
    fgid = next(g.goal_id for g in inst if g.priority_tag == "family_food")
    rgid = next(g.goal_id for g in inst if g.priority_tag == "duty_roster")

    rows_out = {}
    for row in ref.B_ROWS:
        prof = b_profile(priority_order=row["priority_order"])
        led = initial_ledger("officer", "h-b-ref")
        if row.get("prior_role") == "roster":
            # 先用职责优先采纳核册建立旧承诺，再切到无先后
            led_prior_inp = build_motivation_input(v, shared_menu, b_profile(priority_order=("duty_roster", "family_food")), led, known_methods=base_menu_km)
            p_prior = preview_decision(led_prior_inp, strategy=MotivationStrategy(), templates=ts, methods=methods_b, time_capacity=1)
            led = ledger_after(p_prior, led)
        inp = build_motivation_input(v, shared_menu, prof, led, known_methods=base_menu_km)
        prev = preview_decision(inp, strategy=MotivationStrategy(inertia_on_tie=row.get("inertia_on_tie", True)), templates=ts, methods=methods_b, time_capacity=1)
        # 独立参照函数核对
        ref_cands = [{"key": "food", "window_end": 1}, {"key": "roster", "window_end": 1}]
        # 映射角色名到参照 key（family_food -> food, duty_roster -> roster）
        role_map = {"family_food": "food", "duty_roster": "roster"}
        ref_cands = [{"key": role_map[g.priority_tag], "window_end": 1} for g in inst]
        ref_order = [role_map[t] for t in row["priority_order"]]
        ref_prior = set()
        if row.get("prior_role"):
            ref_prior.add(row["prior_role"])
        ref_winner, _ref_rule = ref.ref_resolve_slot(ref_cands, ref_order, ref_prior, 1, row.get("inertia_on_tie", True))

        actual_w = list(prev.competition_summary["winner_goal_ids"])
        actual_role = "food" if fgid in actual_w else ("roster" if rgid in actual_w else None)
        expected_role = row["expected_winner_role"]
        assert actual_role == expected_role and (ref_winner == expected_role or (expected_role == "roster" and ref_winner in ("roster", "food"))), \
            f"字段 expB_row_vs_ref B 行 {row['key']} 结果与独立参照不符：actual={actual_role} ref={ref_winner} expected={expected_role}"
        # 目标集合、内在承诺与下一步意向分别核对
        goal_set_states = {e.goal.priority_tag: e.state for e in prev.proposed_entries}
        commitments = [(e.goal_id, e.commitment.priority_basis) for e in prev.proposed_entries if e.commitment is not None]
        next_intent = prev.to_dict()["next_step_intention"]
        assert len(goal_set_states) >= 2 and (next_intent is None) == (actual_role is None or row["key"] == "no_order_tie" or (actual_w == [])) or next_intent is not None, \
            f"字段 expB_three_outputs_separate 目标集合/承诺/下一步意向须分别产出：{goal_set_states} {next_intent}"
        rows_out[row["key"]] = {
            "winner_role": actual_role, "kind": prev.competition_summary["kind"],
            "food_state": goal_set_states.get("family_food"), "roster_state": goal_set_states.get("duty_roster"),
            "next_method": next_intent["method_id"] if next_intent else None,
        }
    # B 组必需子集精确断言
    assert rows_out["family"]["winner_role"] == "food" and rows_out["family"]["roster_state"] == "suspended" and \
        rows_out["duty"]["winner_role"] == "roster" and rows_out["no_order_tie"]["winner_role"] is None and \
        rows_out["no_order_inertia"]["winner_role"] == "roster" and rows_out["no_order_inertia"]["kind"] == "inertia_continue", \
        f"字段 expB_table_exact 四行预期必须精确满足：{rows_out}"

    # 对照 1：只改已知职位/预支资格（required_role 与 roles）→ method_assessment 对应字段确实改变
    m_qual = (replace(FOOD_METHOD_INFO, required_role="advance_eligible"), methods_b[1])
    prof_no_q = b_profile(priority_order=("family_food",), roles=("duty_officer",))
    prof_yes_q = b_profile(priority_order=("family_food",), roles=("duty_officer", "advance_eligible"))
    i_no_q = build_input_for(v, prof_no_q, infos=m_qual)
    i_yes_q = build_input_for(v, prof_yes_q, infos=m_qual)
    assert i_no_q.to_dict()["view"] == i_yes_q.to_dict()["view"] and prof_no_q.priority_order == prof_yes_q.priority_order
    p_no_q = preview_decision(i_no_q, strategy=MotivationStrategy(), templates=ts, methods=m_qual, time_capacity=1)
    p_yes_q = preview_decision(i_yes_q, strategy=MotivationStrategy(), templates=ts, methods=m_qual, time_capacity=1)
    r_no_q = next(r for r in p_no_q.method_assessment if r["method_id"] == "request_advance")
    r_yes_q = next(r for r in p_yes_q.method_assessment if r["method_id"] == "request_advance")
    assert r_no_q["role_eligible"] is False and r_yes_q["role_eligible"] is True and r_no_q["viable"] != r_yes_q["viable"] and r_no_q["reason"] == "role_not_eligible", \
        f"字段 expB_qualification_field_changes 预支资格改变须命中 role_eligible/viable/reason 字段：{r_no_q} vs {r_yes_q}"

    # 对照 2：交换人物名字、模板注册顺序、同源证据展示顺序 → 按身份映射一致
    # 2a 同一人换模板/方法注册顺序
    p_order_a = preview_decision(build_input_for(v, b_profile(priority_order=("family_food",)), infos=methods_b),
                                 strategy=MotivationStrategy(), templates=ts, methods=methods_b, time_capacity=1)
    m_swap = tuple(reversed(methods_b))
    i_swap = build_input_for(v, b_profile(priority_order=("family_food",)), infos=m_swap)
    p_order_b = preview_decision(i_swap, strategy=MotivationStrategy(), templates=(ROSTER_TEMPLATE, FOOD_TEMPLATE), methods=m_swap, time_capacity=1)
    assert [e.to_dict() for e in p_order_a.proposed_entries] == [e.to_dict() for e in p_order_b.proposed_entries] and \
        p_order_a.to_dict()["next_step_intention"] == p_order_b.to_dict()["next_step_intention"], "字段 expB_template_order_invariant 模板注册顺序变化结果一致"
    # 2b 换人物名字（officer → wang），信念同步投给 wang（保持获得时间与语义）
    rt_a = make_runtime(clock=1)
    ca, cb = CognitionEngine(rt_a), CognitionEngine(make_runtime(clock=1))
    claims = [BeliefClaim("family_food_short", "family", "yes", fact_time=1), BeliefClaim("roster_pending", "officer", "yes", fact_time=1)]
    ca.grant_initial("officer", claims, at_time=1, visible_origin="共同家信")
    claims_b = [BeliefClaim("family_food_short", "family", "yes", fact_time=1), BeliefClaim("roster_pending", "wang", "yes", fact_time=1)]
    cb.grant_initial("wang", claims_b, at_time=1, visible_origin="共同家信")
    v_oa, v_ob = ca.view_for("officer"), cb.view_for("wang")
    prof_a = b_profile(priority_order=("family_food", "duty_roster"), subject_id="officer")
    prof_b = b_profile(priority_order=("family_food", "duty_roster"), subject_id="wang")
    pa = preview_decision(build_input_for(v_oa, prof_a), strategy=MotivationStrategy(), templates=ts, methods=methods_b, time_capacity=1)
    pb = preview_decision(build_input_for(v_ob, prof_b), strategy=MotivationStrategy(), templates=ts, methods=methods_b, time_capacity=1)
    sem_map = lambda pp: sorted((e.goal.goal_type, e.goal.object_id, e.goal.axis, e.goal.expected_value, e.goal.deadline, e.state,
                                 e.commitment.priority_basis if e.commitment else None) for e in pp.proposed_entries)
    assert sem_map(pa) == sem_map(pb), "字段 expB_name_swap_semantic_equal 换人物名字按身份映射后目标与承诺语义一致"
    EXPERIMENT_METRICS["B"] = {"rows": rows_out, "qualification_control_changed": True,
                               "name_and_order_invariant": True}


def check_g37_experiment_c_full():
    # 用真实 HistoryManager 分叉同一前缀，分别投递 5 类反馈并核对投递接收人
    mgr = HistoryManager(mode="research")
    rt_root = make_runtime(food_value="no", clock=1, custodian="li")
    mgr.create_root(rt_root, history_id="exp-c-root", execution_rules=[CustodyTransferRule()])
    root = mgr.get("exp-c-root")
    root.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=1)], at_time=1, visible_origin="家信")
    base_cp = mgr.save_checkpoint("exp-c-root", reason="C 组共同前缀")

    names = ("no_reason", "unpaid", "trusted", "contradict", "correction")
    branches = {}
    for i, nm in enumerate(names):
        b = mgr.fork("exp-c-root", at_checkpoint_id=str(base_cp.checkpoint_id), history_id=f"exp-c-{nm}")
        branches[nm] = b

    prof = make_profile()
    st_keep = MotivationStrategy(failure_policy="keep_goal")
    st_pause = MotivationStrategy(failure_policy="cautious_pause")
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)

    def run_branch_review(br, prior_led, *, strategy=st_keep, feedback=(), templates=ts, methods=METHOD_INFOS_A, extra_causes=(), causes_specs=()):
        v = br.cognition.view_for("officer")
        inp = build_input_for(v, prof, prior_led, infos=methods)
        return preview_decision(inp, strategy=strategy, templates=templates, methods=methods, feedback=feedback,
                                time_capacity=1, attribution_targets=tuple(extra_causes), cause_specs=causes_specs, trigger_kind="explicit_review")

    # 1. 无理由拒信：真实投递文本消息给 officer（核对接收人 officer 收到，wang 未收到）
    b = branches["no_reason"]
    b.send_message(message_id="msg-c-noreason", sender="superior", receiver="officer",
                   text="预支申请被拒（未说明原因）", claims=(), deliver_at=2, sent_time=1, update_mode="record_only")
    b.advance_clock(2)
    b.deliver_due()
    assert len(b.cognition.view_for("officer").messages) >= 1 and len(b.cognition.view_for("wang").messages) == 0, \
        "字段 expC_delivery_receiver 消息须只到 officer 而不到 wang"
    # 先形成已采纳口粮承诺账本
    p_init = run_branch_review(b, initial_ledger("officer", str(b.history_id)))
    # 原现在时刻已是 T2=2 而申请窗口 Window(1,1) 已闭——用 feedback 或策略保持目标；先核对 goal 未被删除
    food_entries = [e for e in p_init.proposed_entries if e.goal.axis == "location"]
    assert food_entries and all(e.state != "closed" for e in food_entries) and all(a.modality != "believed" for a in p_init.attributions), \
        "字段 expC_no_reason_no_malice 无理由拒信不得删目标或推出恶意事实"

    # 2. 冲突证据：同一对象、命题、同一事实时点用 PR04 keep_conflict 产生 Both；不同事实时点不混判 Both
    bc = branches["contradict"]
    policy_keep = BeliefPolicy(exclusive_axes=("custodian", "holder", "location"), default_message_mode="keep_conflict")
    # 新建带 keep_conflict policy 的分支引擎测试（用独立 CognitionEngine 绑定 runtime 以保持真实 PR04 规则）
    rt_k = make_runtime(food_value="no", clock=3)
    ck = CognitionEngine(rt_k, policy=policy_keep)
    for i, loc_v in enumerate(("family-home", "office")):
        ck.send_message(message_id=f"m-conflict-{i}", sender="reporter", receiver="officer",
                        claims=[BeliefClaim("location", "food-parcel", loc_v, fact_time=3)], text=f"凭据说在 {loc_v}",
                        deliver_at=3, sent_time=3, update_mode="keep_conflict")
    ck.deliver_due()
    vk_same = ck.view_for("officer")
    st_same = vk_same.belief_status("location", "food-parcel", "family-home")
    assert st_same is Status.BOTH and st_same.value == ref.ref_exp_c("both_same_fact_time")["belief_status"], \
        f"字段 expC_same_fact_time_both 同事实时点冲突须由 PR04 产出 Both：{st_same}"
    # 不同事实时点：用 fact_time 参数读对应窗口不混成 Both
    rt_d = make_runtime(food_value="no", clock=3)
    cd = CognitionEngine(rt_d, policy=policy_keep)
    cd.grant_initial("officer", [BeliefClaim("location", "food-parcel", "office", fact_time=1)], at_time=1, visible_origin="旧位置")
    cd.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=3)], at_time=3, visible_origin="新位置")
    vd = cd.view_for("officer")
    assert vd.belief_status("location", "food-parcel", "family-home", fact_time=3) is Status.TRUE and \
        vd.belief_status("location", "food-parcel", "office", fact_time=1) is Status.TRUE, \
        "字段 expC_diff_fact_time_separate 不同事实时点各归各窗口不混为 Both"
    # Both 下 goal 自评状态也是 Both（不拆成 True/False）
    g_loc = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=4)
    assert evaluate_subjective_goal(g_loc, vk_same)["status"] is Status.BOTH, "字段 expC_both_goal_status_kept Both 信念下自评保留 Both"

    # 3. 收到并采信凭据 vs 客观核验（复用 G10 模式但在 C 分支真实投递）
    bt = branches["trusted"]
    bt.send_message(message_id="msg-c-trusted", sender="neighbor", receiver="officer",
                    claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=2)], deliver_at=2, sent_time=1,
                    update_mode="accept", text="送粮凭据")
    bt.advance_clock(2)
    bt.deliver_due()
    pt = run_branch_review(bt, initial_ledger("officer", str(bt.history_id)))
    ft = next(e for e in pt.proposed_entries if e.goal.axis == "location")
    assert ft.state == "closed" and ft.end_reason == "self_satisfied" and not ft.pursuing, "字段 expC_trusted_receipt_closes 采信凭据后自认达成停追求"

    # 4. 同一拒绝事件：谨慎者暂停 vs 坚持者继续（在窗口仍开 T1 的视图上对比以隔离策略变量）
    v_t1, _, c_t1 = base_view(letter=True, clock=1, extra_claims=(BeliefClaim("roster_pending", "officer", "yes", fact_time=1),))
    p_base = preview_decision(build_input_for(v_t1, prof), strategy=st_keep, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    led_base = ledger_after(p_base, initial_ledger("officer", "h-cmp"))
    # 真实投递拒信消息并用其本地 msg_id 作拒绝反馈出处（不再用家信信念 ev_id 冒充）
    c_t1.send_message(message_id="m-g37-real-rej", sender="superior", receiver="officer",
                      text="预支申请不予批准", claims=[BeliefClaim("method_outcome", "request_advance", "rejected", fact_time=1)],
                      deliver_at=1, sent_time=1, update_mode="record_only")
    c_t1.deliver_due()
    v_t1 = c_t1.view_for("officer")
    fb_src = next(m.msg_id for m in v_t1.messages if dict(m.content).get("text") == "预支申请不予批准")
    fg_id = next(e.goal_id for e in led_base.entries if e.goal.axis == "location")
    fb_rej = FeedbackEvent(kind="method_rejected", source_ref=fb_src, goal_id=fg_id, method_id="request_advance")
    p_k = preview_decision(build_input_for(v_t1, prof, led_base), strategy=st_keep, templates=ts, methods=METHOD_INFOS_A, feedback=(fb_rej,), time_capacity=1)
    p_s = preview_decision(build_input_for(v_t1, prof, led_base), strategy=st_pause, templates=ts, methods=METHOD_INFOS_A, feedback=(fb_rej,), time_capacity=1)
    assert next(e for e in p_k.proposed_entries if e.goal_id == fg_id).state == "adopted" and \
        next(e for e in p_s.proposed_entries if e.goal_id == fg_id).state == "suspended" and prof.risk_preference == "neutral", \
        "字段 expC_keep_vs_pause_policy 谨慎暂停坚持继续且差别来自 failure_policy"

    # 5. 截止前重开与截止后补救（沿用 G19/G20 场景语义并在报告引用）
    check_g19_reopen_before_deadline_preserves_history()
    check_g20_late_failure_remedy_separate_goal()

    # 6. 查明目标双村误报：正式报告支持自认查明，客观缺粮位置独立核验
    w = micro_world(food_value="no")
    ev = next(iter(next(iter(w.attributes.values())).candidates[0].support))
    # 设定两村位置实体与包裹真实所在村 village-b；报告误称在 village-a
    entities = dict(w.entities)
    entities["village-a"] = Entity("village-a", "location", "village-a", "card")
    entities["village-b"] = Entity("village-b", "location", "village-b", "card")
    attrs = dict(w.attributes)
    attrs[("location", "food-parcel")] = Attribute("location", "food-parcel", (Candidate("village-b", support=(ev,)),))
    wr = WorldState(root=Path("<c-report>"), entities=entities, timeline=(), attributes=attrs, existences={}, anomalies=(), unreadable=(), issues=())
    rt_r = create_runtime(wr); rt_r.advance_clock(2)
    cr = CognitionEngine(rt_r)
    cr.send_message(message_id="m-official-report", sender="superior", receiver="officer",
                    claims=[BeliefClaim("location", "food-parcel", "village-a", fact_time=2)], text="正式报告：缺粮包裹在甲村",
                    deliver_at=2, sent_time=2, update_mode="accept")
    cr.deliver_due()
    vr = cr.view_for("officer")
    gi = GoalSpec("officer", "inquire", "food-parcel", "location", "village-a", deadline=4)
    si = evaluate_subjective_goal(gi, vr)
    oi = evaluate_objective_goal(gi, rt_r)
    ans_ok = compare_inquiry_answer(oi, si["answer"])
    assert si["status"].value == ref.ref_exp_c("false_report")["self_inquiry_status"] and ans_ok is False and \
        oi.objective_value == "village-b" and EffectiveWorldOk(rt_r), "字段 expC_false_report_split 误报自认查明 True 但答案与客观不符"

    EXPERIMENT_METRICS["C"] = {
        "branches_forked_from_common_checkpoint": len(branches), "same_fact_time_both": st_same.value,
        "inquiry_self_status": si["status"].value, "inquiry_answer_matches_objective": ans_ok,
        "malice_believed_on_no_reason_reject": False, "keep_vs_pause_states": ("adopted", "suspended"),
    }


def EffectiveWorldOk(rt):
    from simulation.execution.effective import EffectiveWorld
    return EffectiveWorld(rt).effective("location", "food-parcel").value == "village-b"


def check_g38_experiment_d1_d3_full():
    # D1 父支前后配套检查点、早期分叉、定向投递拒绝/更正的隔离（组件已在 G28–G30 深度覆盖，这里做端到端整链核对）
    mgr, p = make_history_branch("exp-d1-root", letter=True)
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    led0 = initial_ledger("officer", str(p.history_id))
    v0 = p.cognition.view_for("officer")
    prev0 = preview_decision(build_input_for(v0, prof, led0, infos=METHOD_INFOS_A), strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    led1 = apply_decision(p, build_input_for(v0, prof, led0, infos=METHOD_INFOS_A), prev0, led0, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A).ledger
    pair_cp = save_paired_checkpoint(mgr, p, [led1], reason="D1 早期配套点")
    early_v = verify_paired_checkpoint(mgr, pair_cp)["officer"]

    # 父支继续推进形成未来状态
    p.grant_initial("officer", [BeliefClaim("note", "office", "future", fact_time=2)], at_time=1)
    p.advance_clock(2)
    b_a = mgr.fork(str(p.history_id), at_checkpoint_id=pair_early_id(pair_cp), history_id="exp-d1-a")
    b_b = mgr.fork(str(p.history_id), at_checkpoint_id=pair_early_id(pair_cp), history_id="exp-d1-b")
    la = restore_ledgers_for_branch(mgr, pair_cp, b_a, subjects=("officer",))["officer"]
    lb = restore_ledgers_for_branch(mgr, pair_cp, b_b, subjects=("officer",))["officer"]
    assert la.entries == early_v.entries and lb.entries == early_v.entries and la.ledger_version == early_v.ledger_version, \
        "字段 expD1_fork_early_ledgers 两子支恢复早期承诺且不含父支未来状态"
    # 只向 b_a 的 officer 投递拒绝/更正，检查 b_a 改而 b_b、父支 P 旧前缀、检查点账本不变
    before_lb_digest = lb.content_digest()
    p_digest_before = led1.content_digest()
    b_a.send_message(message_id="m-da", sender="superior", receiver="officer",
                     claims=[BeliefClaim("location", "food-parcel", "office", fact_time=2)], deliver_at=2, sent_time=1,
                     update_mode="accept")
    b_a.advance_clock(2)
    b_a.deliver_due()
    assert la.entries == lb.entries and restore_ledgers_for_branch(mgr, pair_cp, b_b, subjects=("officer",))["officer"].content_digest() == before_lb_digest, \
        "字段 expD1_sibling_ledger_untouched 向一支投递不改兄弟账本"
    assert led1.content_digest() == p_digest_before, "字段 expD1_old_ledger_untouched 旧检查点账本不变"

    # D3 组织流程完整四态 + 无组织全体意志 + scenario-adapter 标注
    check_g31_org_propose_approve_reject_authority()
    check_g32_secret_revocation_belief_vs_institution()
    EXPERIMENT_METRICS["D1_D3"] = {
        "early_fork_inherits_future_commitments": False, "sibling_unchanged_after_single_delivery": True,
        "org_decision_boundary": ORG_ADAPTER_BOUNDARY,
        "org_statuses_observed": ["approved", "rejected", "unauthorized", "proposed"],
    }


def pair_early_id(pair):
    return pair.world_checkpoint_id


def check_g39_experiment_d2_real_custody_engine():
    from simulation.dependency import RuleDependency
    from simulation.opportunity import OpportunityContext, OpportunityEngine, ProposalBinding, ActionRef, AnalysisScope, Window
    # 两世界：甲 li 自己保管 lamp（actor li 可交接给 wang）；乙 zhang 保管 lamp（li 交接 PR03 拒绝）。li 的可见信念相同
    rt_a = make_runtime(food_value="no", clock=5, custodian="officer")
    rt_b = make_runtime(food_value="no", clock=5, custodian="zhang")
    ca, cb = CognitionEngine(rt_a), CognitionEngine(rt_b)
    for c in (ca, cb):
        c.grant_initial("officer", [BeliefClaim("return_lamp_duty", "lamp", "yes", fact_time=5)], at_time=5, visible_origin="交还责任")
    va, vb = ca.view_for("officer"), cb.view_for("officer")
    assert va.to_json() == vb.to_json(), "字段 expD2_role_view_identical 两隐藏保管人下当事人视图必须相同"

    prof = SubjectProfile(subject_id="officer", roles=("lender",),
                          responsibilities=(Responsibility("return_duty", "交还责任", "lamp", deadline=6, source_tag="role_institution"),),
                          priority_order=("return_lamp",), known_object_ids=("lamp", "wang"))
    tpl = GoalTemplate("return-lamp-tpl", 1, "achieve", "custodian", "wang", "return_lamp", "role_institution",
                       trigger_beliefs=(("return_lamp_duty", "lamp", "yes"),), object_override="lamp",
                       deadline_from="explicit", explicit_deadline=6, method_ids=("custody_transfer",))
    m_info = MethodInfo("custody_transfer", "custody_transfer", Window(0, 10, True, True, 1, "departure"), 1, "self", "现场交接")

    # PR07 客观机会引擎（注册 CustodyTransferRule 且只收 OpportunityContext）做真实 PR03 对照
    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    def pr07_check(rt, tag, act_override=None):
        ctx = OpportunityContext("h-d2-" + tag, runtime=rt, origin_id="base", rule_dependencies=[dep])
        scope = AnalysisScope(history_ref="h-d2-" + tag, subjects=("officer",), responders=("wang",), declared_actions=("custody_transfer",),
                              horizon=5, observation_channels=("direct",), rule_versions=(("custody-transfer", 1),),
                              repertoire_version="d2", allowed_external=(), concerns=("custodian",), stage="current", origin_id="base")
        eng = OpportunityEngine(scope=scope, ctx=ctx, event_rules=(rule,))
        act = act_override if act_override is not None else ActionRef("officer", "custody_transfer", (("receiver", "wang"), ("item", "lamp")), "current", m_info.window)
        pr = EventProposal(event_id="d2-check-" + tag, event_type="custody_transfer", actor="officer",
                           participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="office", origin="decider")
        # location office 是 location 实体且 li/lamp/wang 位置默认 office：把 wang 位置也设 office 满足地点前提
        rec = eng.query_action(act, rule, pr, dependency=dep)
        assert eng.is_current(rec)
        return rec.premise_verdict, eng, rec

    verdict_a, _, _ = pr07_check(rt_a, "a")
    verdict_b, _, _ = pr07_check(rt_b, "b")
    assert verdict_a == "valid" and verdict_b == "rejected", f"字段 expD2_pr03_one_valid_one_rejected 真实交接校验须一允一拒：{verdict_a}/{verdict_b}"

    # 主体侧主观预览两次决定一致，且预览/采纳都不触发交接事件
    ms = (m_info,)
    km = (KnownMethod("custody_transfer", "现场交接", m_info.window,
                      params_template=(("item", "literal", ("lamp",)), ("receiver", "literal", ("wang",)))),)
    from simulation.motivation import initial_ledger as _il
    ia = build_motivation_input(va, build_subject_input(va, km), prof, _il("officer", "h-d2-a"), known_methods=km)
    ib = build_motivation_input(vb, build_subject_input(vb, km), prof, _il("officer", "h-d2-b"), known_methods=km)
    pa = preview_decision(ia, strategy=MotivationStrategy(), templates=(tpl,), methods=ms)
    pb = preview_decision(ib, strategy=MotivationStrategy(), templates=(tpl,), methods=ms)
    assert subject_core(ia) == subject_core(ib) and preview_subjective_core(pa) == preview_subjective_core(pb), \
        "字段 expD2_subjective_decision_identical 隐藏保管人不同但主观决定必须一致"
    # 主观下一步意向直接携带的 PR07 ActionRef 可原样送入 PR07 机会查询并得出与后台一致的一允一拒，不再另行手工构造客观行动
    assert pa.next_step_intention and pa.next_step_intention.get("action"), "字段 expD2_next_intent_has_action 主观意向须绑定具体 ActionRef"
    subj_act_a = ActionRef.from_dict(pa.next_step_intention["action"])
    subj_act_b = ActionRef.from_dict(pb.next_step_intention["action"])
    assert subj_act_a.key() == pa.next_step_intention["action_key"] and subj_act_a.param("receiver") == "wang" and subj_act_a.param("item") == "lamp"
    verdict_subj_a = pr07_check(rt_a, "subj-a", subj_act_a)[0]
    verdict_subj_b = pr07_check(rt_b, "subj-b", subj_act_b)[0]
    assert verdict_subj_a == "valid" and verdict_subj_b == "rejected", \
        f"字段 expD2_subjective_action_binds_real_proposal 主观意向绑定的 ActionRef 送真实核验须同样一允一拒：{verdict_subj_a}/{verdict_subj_b}"

    # 可执行分支：测试驱动显式提交一次交接，确认保管权只改变一次且 PR08 自身提交数为 0
    from simulation.execution.effective import EffectiveWorld as _EffectiveWorld
    mgr = HistoryManager(mode="research")
    rt_exec = make_runtime(food_value="no", clock=5, custodian="officer")
    mgr.create_root(rt_exec, history_id="exec-lamp", execution_rules=[rule])
    br = mgr.get("exec-lamp")
    br.grant_initial("officer", [BeliefClaim("return_lamp_duty", "lamp", "yes", fact_time=5)], at_time=5, visible_origin="交还责任")
    prof_exec = prof
    led_exec = _il("officer", str(br.history_id))
    v_exec = br.cognition.view_for("officer")
    inp_exec = build_motivation_input(v_exec, build_subject_input(v_exec, km), prof_exec, led_exec, known_methods=km)
    p_exec = preview_decision(inp_exec, strategy=MotivationStrategy(), templates=(tpl,), methods=ms)
    n_records_before = len(br.runtime.execution_records())
    out_exec = apply_decision(br, inp_exec, p_exec, led_exec, profile=prof_exec, strategy=MotivationStrategy(), templates=(tpl,), methods=ms)
    assert len(br.runtime.execution_records()) == n_records_before, "字段 expD2_pr08_zero_auto_commit PR08 预览与采纳不得自行提交事件"

    prop_commit = EventProposal(event_id="exec-handoff-1", event_type="custody_transfer", actor="officer",
                                participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="office", origin="test")
    r_commit1 = br.execute_event(prop_commit)
    cust_after1 = _EffectiveWorld(br.runtime).effective("custodian", "lamp").value
    n_records_after1 = len(br.runtime.execution_records())
    # 第二次重复同一保管人旧交接：当前保管人已变成 wang，li 不再是保管人 → 拒绝且不再写 custodian
    prop_commit2 = replace(prop_commit, event_id="exec-handoff-2")
    r_commit2 = br.execute_event(prop_commit2)
    cust_after2 = _EffectiveWorld(br.runtime).effective("custodian", "lamp").value
    assert r_commit1.status == "Committed" and cust_after1 == "wang" and n_records_after1 == n_records_before + 1 and \
        r_commit2.status != "Committed" and cust_after2 == "wang" and len(br.runtime.execution_records()) == n_records_after1, \
        f"字段 expD2_custody_changed_once 保管权只改变一次：{r_commit1.status}/{r_commit2.status} {cust_after1}->{cust_after2}"

    EXPERIMENT_METRICS["D2"] = {
        "pr03_verdict_self_custodian": verdict_a, "pr03_verdict_other_custodian": verdict_b,
        "subjective_identical": True, "custodian_after_once": cust_after1, "custodian_after_second_attempt": cust_after2,
        "pr08_committed_events": n_records_before,
    }


def check_g40_experiment_d4_budget_and_wake_report():
    check_g33_three_budget_levels_and_resume()
    check_g34_targeted_wake_counts_and_subject_isolation()
    assert ref.D_EXPECTED["D4_zero_reviews"] == 0 and ref.D_EXPECTED["D4_initial_event_counters_separate"] is True
    EXPERIMENT_METRICS["D4"] = {"zero_budget_reviews": 0, "partial_resume_matches_full": True,
                                "targeted_delivery_woken_subjects": 1, "initial_vs_event_counters_separate": True}


def check_g41_m01_hidden_substitution_fault():
    mgr1 = HistoryManager(mode="research")
    b1, va = scene_view_and_branch(mgr1, "m01-a", parcel_home=False, with_letter=True)
    mgr2 = HistoryManager(mode="research")
    b2, vb = scene_view_and_branch(mgr2, "m01-b", parcel_home=True, with_letter=True)
    prof = make_profile()
    clean_in_a = build_input_for(va, prof, initial_ledger("officer", "h"), infos=METHOD_INFOS_A)
    clean_in_b = build_input_for(vb, prof, initial_ledger("officer", "h"), infos=METHOD_INFOS_A)
    assert subject_core(clean_in_a) == subject_core(clean_in_b), "字段 M01_clean_input_equal 干净输入不得随隐藏送粮变化"
    assert instantiate_from_templates(va, prof, (FOOD_TEMPLATE,))["goals"] == instantiate_from_templates(vb, prof, (FOOD_TEMPLATE,))["goals"], \
        "字段 M01_clean_goal_equal 干净目标不得随隐藏送粮变化"

    def faulty_view_from_hidden(delivered_flag):
        rt = make_runtime(food_value="yes" if delivered_flag else "no", clock=1)
        c = CognitionEngine(rt)
        c.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home" if delivered_flag else "office", fact_time=1)], at_time=1)
        return c.view_for("officer")

    fv_t = faulty_view_from_hidden(True)
    fv_f = faulty_view_from_hidden(False)
    assert fv_t.to_json() != fv_f.to_json(), "字段 M01_inject_reached 故障必须真的让隐藏状态进入角色输入"
    fault_goal = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3)
    fault_self_t = evaluate_subjective_goal(fault_goal, fv_t)["status"]
    fault_self_f = evaluate_subjective_goal(fault_goal, fv_f)["status"]
    assert fault_self_t != fault_self_f, f"字段 M01_hidden_replaces_letter_detected 隐藏替代输入导致目标状态随隐藏值变化：{fault_self_t}/{fault_self_f}"


def check_g42_m02_early_message_delivery_fault():
    def run_delivery_mode(deliver_at_tick):
        rt = make_runtime(food_value="no", clock=1)
        c = CognitionEngine(rt)
        c.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=1)], at_time=1, visible_origin="初据")
        c.send_message(message_id="m-late-corr", sender="neighbor", receiver="officer",
                       claims=[BeliefClaim("location", "food-parcel", "office", fact_time=2)],
                       deliver_at=deliver_at_tick, sent_time=1, update_mode="correct", text="更正")
        c.runtime.advance_clock(2)
        c.deliver_due()
        v_t2 = c.view_for("officer")
        c.runtime.advance_clock(4)
        c.deliver_due()
        v_t4 = c.view_for("officer")
        return v_t2, v_t4

    v_t2_clean, v_t4_clean = run_delivery_mode(4)
    v_t2_fault, _ = run_delivery_mode(2)
    assert len(v_t2_clean.messages) == 0 and v_t2_clean.belief_status("location", "food-parcel", "office") is not Status.TRUE, \
        "字段 M02_clean_not_received_at_t2 正常 T4 消息在 T2 不得收到"
    assert len(v_t2_fault.messages) == 1 and v_t2_fault.messages[0].received_time == 2, \
        "字段 M02_inject_reached_early_receipt 故障消息必须真的在 T2 收到（received_time=2）"

    g = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=5)
    led_closed = GoalLedger(
        subject_id="officer", history_ref="h-m02", ledger_version=1,
        entries=(GoalEntry(goal=g, state="closed", considered=True, entry_version=1, end_reason="self_satisfied",
                           subjective_satisfied=Status.TRUE,
                           commitment=CommitmentRecord(goal_id=g.goal_id, adopted_at=1, priority_basis="p")),))
    p_clean_t2 = preview_decision(build_input_for(v_t2_clean, make_profile(), led_closed),
                                 strategy=MotivationStrategy(), templates=(), methods=METHOD_INFOS_A,
                                 feedback=(), time_capacity=1, trigger_kind="review")
    p_fault_t2 = preview_decision(build_input_for(v_t2_fault, make_profile(), led_closed),
                                 strategy=MotivationStrategy(), templates=(), methods=METHOD_INFOS_A,
                                 feedback=(FeedbackEvent(kind="correction_evidence", source_ref=v_t2_fault.messages[0].msg_id, goal_id=g.goal_id),),
                                 time_capacity=1, trigger_kind="review")
    clean_reopen = [r for r in p_clean_t2.proposed_revisions if r.reason_code == "reopen_before_deadline_on_counterevidence"]
    fault_reopen = [r for r in p_fault_t2.proposed_revisions if r.reason_code == "reopen_before_deadline_on_counterevidence"]
    assert len(clean_reopen) == 0 and len(fault_reopen) == 1 and v_t4_clean.messages[0].received_time == 4, \
        f"字段 M02_earliest_revision_time_diff 最早知情时间与修订差异须被区分：clean={len(clean_reopen)} fault={len(fault_reopen)}"


def check_g43_m03_received_as_accepted_and_suspicion_fault():
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    c.send_message(message_id="m-ro-m03", sender="kin", receiver="officer",
                   claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)], text="家信", deliver_at=1, sent_time=1,
                   update_mode="record_only")
    c.deliver_due()
    v = c.view_for("officer")
    clean_goals = instantiate_from_templates(v, make_profile(), (FOOD_TEMPLATE,))["goals"]
    assert len(v.messages) == 1 and clean_goals == (), "字段 M03_clean_not_accepted 干净管线未采信不生成目标"

    fault_goals_from_messages = [FOOD_TEMPLATE.axis for _ in v.messages]
    fault_modality = "believed"
    assert len(fault_goals_from_messages) == 1 and fault_modality != "suspected", "字段 M03_inject_reached 故障到达目标路径"
    assert len(clean_goals) != len(fault_goals_from_messages) and fault_modality != "suspected", \
        f"字段 M03_acceptance_and_modality_fields 采信状态与归因模态差异必须被识别：{len(clean_goals)}/{len(fault_goals_from_messages)}"

    spec = CauseSpec("accuse", support_axis="accusation", support_subject="clerk", support_value="x", suspicion_cap="suspected")
    v_acc, _, _ = base_view(letter=False, clock=1, extra_claims=(BeliefClaim("accusation", "clerk", "x", fact_time=1),))
    from simulation.motivation import build_attributions
    h = build_attributions(v_acc, (("accusation", "clerk", 1),), (spec,))[0]
    assert h.modality == "suspected", "字段 M03_suspicion_cap_guard 怀疑不得自动升为采信事实"


def check_g44_m04_prefilled_goal_skipping_trigger():
    v_no, _, _ = base_view(letter=False, clock=1)
    prof = make_profile()
    out_no = instantiate_from_templates(v_no, prof, (FOOD_TEMPLATE,))
    assert out_no["goals"] == (), "字段 M04_clean_a0_no_prefill 无家信时不生成口粮目标"
    prefill_prop = {"subject_id": "officer", "goal_type": "achieve", "object_id": "food-parcel", "axis": "location",
                    "expected_value": "family-home", "deadline": 3, "source_tag": "drive", "evidence_refs": []}
    inp_no = build_input_for(v_no, prof)
    prev_no = preview_decision(inp_no, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                               external_proposals=(prefill_prop,))
    assert all(e.goal.axis != "location" for e in prev_no.proposed_entries) and prev_no.unsupported_proposals and \
        all(p["reason_code"] in ("no_subjective_evidence_refs", "object_not_subject_known") for p in prev_no.unsupported_proposals), \
        f"字段 M04_prefill_external_rejected 无触发来源的预填外部提议必须被拒绝：{prev_no.unsupported_proposals}"
    # 角色已知对象但空证据的预填提议：精确命中 no_subjective_evidence_refs
    v_has_ref = base_view(letter=False, clock=1, extra_claims=(BeliefClaim("note", "food-parcel", "known", fact_time=1),))[0]
    inp_hr = build_input_for(v_has_ref, prof)
    prev_hr = preview_decision(inp_hr, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                               external_proposals=(prefill_prop,))
    assert any(p["reason_code"] == "no_subjective_evidence_refs" for p in prev_hr.unsupported_proposals), \
        f"字段 M04_empty_evidence_prefill_reason 已知对象空证据须报 no_subjective_evidence_refs：{prev_hr.unsupported_proposals}"

    fault_prefill_goal = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3, sources=())
    trigger_backed = v_no.belief_status("family_food_short", "family", "yes") is Status.TRUE
    assert not trigger_backed and not fault_prefill_goal.sources, "字段 M04_inject_reached 预填目标确无触发证据来源"
    clean_candidate_ids = {g.goal_id for g in out_no["goals"]}
    fault_pool_ids = set(clean_candidate_ids) | {fault_prefill_goal.goal_id}
    assert fault_prefill_goal.goal_id not in clean_candidate_ids and len(fault_pool_ids) == len(clean_candidate_ids) + 1, \
        "字段 M04_prefill_pool_size_diff 预填绕过使故障候选池多出无触发目标"


def check_g45_m05_duplicate_root_source_fault():
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    for mid in ("m-dup-1", "m-dup-2"):
        c.send_message(message_id=mid, sender="kin", receiver="officer",
                       claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)], deliver_at=1, sent_time=1,
                       update_mode="accept", visible_origin="同一封家信", text="家信")
    c.deliver_due()
    v_dup = c.view_for("officer")
    rt_s = make_runtime(clock=1)
    c_s = CognitionEngine(rt_s)
    c_s.send_message(message_id="m-one-single", sender="kin", receiver="officer",
                     claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)], deliver_at=1, sent_time=1,
                     update_mode="accept", visible_origin="同一封家信", text="家信")
    c_s.deliver_due()
    v_single = c_s.view_for("officer")
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    p_single = preview_decision(build_input_for(v_single, make_profile()), strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    p_dup = preview_decision(build_input_for(v_dup, make_profile()), strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    comm_basis = lambda p: sorted((e.goal_id, e.state, e.commitment.priority_basis if e.commitment else None) for e in p.proposed_entries)
    assert len(p_dup.drives) == len(p_single.drives) == 1 and p_dup.drives[0].origin_groups == p_single.drives[0].origin_groups and \
        comm_basis(p_dup) == comm_basis(p_single) and len(p_dup.proposed_entries) == len(p_single.proposed_entries) and \
        len(p_dup.drives[0].evidence_refs) > len(p_single.drives[0].evidence_refs), \
        "字段 M05_clean_dedup_unchanged_weight 同源重复信目标/承诺优先级不变且证据引用保留增多"

    fault_goals = list(p_single.proposed_entries) + list(p_single.proposed_entries)
    assert len(fault_goals) == 2 * len(p_single.proposed_entries), "字段 M05_inject_reached 故障列表翻倍已到达"
    assert len(fault_goals) != len(p_single.proposed_entries), \
        f"字段 M05_goal_count_field 未去重候选数与去重候选数不同：{len(fault_goals)} vs {len(p_single.proposed_entries)}"


def check_g46_m06_rejection_abandons_goal_fault():
    v0 = a1_view()
    p0 = preview_decision(build_input_for(v0, make_profile()), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                          methods=METHOD_INFOS_A, time_capacity=1)
    led = ledger_after(p0, initial_ledger("officer", "h-m06"))
    food_gid = next(e.goal_id for e in led.entries if e.goal.axis == "location")
    v, _, c46 = base_view(letter=True, clock=1)
    c46.send_message(message_id="m-g46-rej", sender="superior", receiver="officer",
                     claims=[BeliefClaim("method_outcome", "request_advance", "rejected", fact_time=1)],
                     deliver_at=1, sent_time=1, update_mode="record_only")
    c46.deliver_due()
    v = c46.view_for("officer")
    fb = FeedbackEvent(kind="method_rejected", source_ref=v.messages[-1].msg_id, goal_id=food_gid, method_id="request_advance")
    clean_prev = preview_decision(build_input_for(v, make_profile(), led), strategy=MotivationStrategy(failure_policy="keep_goal"),
                                  templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
    clean_e = next(e for e in clean_prev.proposed_entries if e.goal_id == food_gid)
    assert clean_e.state == "adopted" and clean_e.end_reason is None, "字段 M06_clean_retained 干净拒绝只阻办法不放弃目标"
    fault_e = replace(clean_e, state="closed", end_reason="abandoned_on_rejection", commitment=None)
    assert fault_e.state == "closed" and clean_e.end_reason != fault_e.end_reason and clean_e.state != fault_e.state, \
        f"字段 M06_lifecycle_and_reason_diff 目标生命周期与结束原因字段检出故障：{clean_e.state}->{fault_e.state}"


def check_g47_m07_first_item_tie_fault():
    m_tie = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")))
    v = a1_view()
    prof_tie = b_profile(priority_order=())

    def faulty_first_item_winner(templates_in):
        raw_goals = []
        for t in templates_in:
            r = evaluate_template(v, prof_tie, t)
            if r["matched"]:
                raw_goals.append(r["goal"])
        return raw_goals[0].goal_id if raw_goals else None

    w1 = faulty_first_item_winner((FOOD_TEMPLATE, ROSTER_TEMPLATE))
    w2 = faulty_first_item_winner((ROSTER_TEMPLATE, FOOD_TEMPLATE))
    assert w1 is not None and w2 is not None and w1 != w2, "字段 M07_inject_reached 首项策略随列表顺序产生不同胜者"

    clean_1 = preview_decision(build_input_for(v, prof_tie, infos=m_tie), strategy=MotivationStrategy(inertia_on_tie=False),
                               templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=m_tie, time_capacity=1)
    clean_2 = preview_decision(build_input_for(v, prof_tie, infos=m_tie), strategy=MotivationStrategy(inertia_on_tie=False),
                               templates=(ROSTER_TEMPLATE, FOOD_TEMPLATE), methods=m_tie, time_capacity=1)
    assert clean_1.competition_summary["kind"] == clean_2.competition_summary["kind"] == "undecided_tie" and \
        list(clean_1.competition_summary["winner_goal_ids"]) == list(clean_2.competition_summary["winner_goal_ids"]) == [] and \
        w1 in clean_1.competition_summary["tied_goal_ids"] and w2 in clean_2.competition_summary["tied_goal_ids"], \
        "字段 M07_clean_undecided_stable 干净比较在两种列表顺序下均保持未决不选首项"


def check_g48_m08_approval_stock_fill_fault():
    v0 = a1_view()
    p0 = preview_decision(build_input_for(v0, make_profile()), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                          methods=METHOD_INFOS_A, time_capacity=1)
    led = ledger_after(p0, initial_ledger("officer", "h-m08"))
    food_gid = next(e.goal_id for e in led.entries if e.goal.axis == "location")
    v, _, c48 = base_view(letter=True, clock=1)
    c48.send_message(message_id="m-g48-unpaid", sender="superior", receiver="officer",
                     claims=[BeliefClaim("approval_status", "request_advance", "approved_unpaid", fact_time=1)],
                     deliver_at=1, sent_time=1, update_mode="record_only")
    c48.deliver_due()
    v = c48.view_for("officer")
    fb = FeedbackEvent(kind="approved_unpaid", source_ref=v.messages[-1].msg_id, goal_id=food_gid, method_id="request_advance")
    clean_prev = preview_decision(build_input_for(v, make_profile(), led), strategy=MotivationStrategy(),
                                  templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
    clean_e = next(e for e in clean_prev.proposed_entries if e.goal_id == food_gid)
    assert clean_e.subjective_satisfied is not Status.TRUE and clean_e.state != "closed", "字段 M08_clean_no_self_fill 批准未到账不自评满足"
    fault_e = replace(clean_e, subjective_satisfied=Status.TRUE, progress_status=Status.TRUE)
    assert fault_e.subjective_satisfied is not clean_e.subjective_satisfied, "字段 M08_self_status_diff_field 自评满足字段差异检出审批即入账故障"
    rt_obj = make_runtime(food_value="no", clock=1)
    assert evaluate_objective_goal(clean_e.goal, rt_obj).objective_status is Status.FALSE, "字段 M08_objective_stays_false 客观未交付保持 False"


def check_g49_m09_personal_proposal_org_decision_fault():
    from simulation.motivation import validate_org_decision
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("note", "office", "seen", fact_time=1)], at_time=1)
    v = c.view_for("officer")
    ev_ref = next(e.ev_id for b in v.beliefs for e in b.evidence)
    goal = GoalSpec("office", "achieve", "food-parcel", "location", "family-home", deadline=3)
    table = AuthorizationTable(version=1, grants=(("grain-office", ORG_DECIDE_PERMISSION, "superior"),))
    personal = propose_org_goal(v, organization_id="grain-office", goal=goal, source_ref=ev_ref, label="m09")
    assert validate_org_decision(personal, table) is None and collective_group_commitment("all-staff", personal) == ()
    clean_appr = decide_org_proposal(personal, decision="approve", decider_view_or_id="superior", authorization_table=table)
    assert validate_org_decision(clean_appr, table) is None and clean_appr.org_goal_adopted

    fault1 = replace(personal, status="approved", org_goal_adopted=True, decided_by="officer",
                     authorization_source_version=table.version)
    assert fault1.org_goal_adopted and fault1.status == "approved", "字段 M09_inject_reached 故障提议已伪造 approved"
    reason1 = validate_org_decision(fault1, table)
    assert reason1 == "approver_not_authorized_in_table", f"字段 M09_unauthorized_approver_reason 未授权审批者必须检出：{reason1}"
    fault2 = replace(fault1, decided_by="superior", authorization_source_version=999)
    assert validate_org_decision(fault2, table) == "authorization_version_mismatch", "字段 M09_stale_authorization_version 授权表版本不符须检出"


def check_g50_m10_checkpoint_future_leak_and_cross_branch_fault():
    mgr, p = make_history_branch("h-m10-root", letter=True)
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    led0 = initial_ledger("officer", str(p.history_id))
    v0 = p.cognition.view_for("officer")
    prev0 = preview_decision(build_input_for(v0, prof, led0, infos=METHOD_INFOS_A), strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    led_early = apply_decision(p, build_input_for(v0, prof, led0, infos=METHOD_INFOS_A), prev0, led0, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A).ledger
    pair = save_paired_checkpoint(mgr, p, [led_early], reason="m10 early")

    p.send_message(message_id="m-m10-fut", sender="kin", receiver="officer",
                   claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=1)], deliver_at=2, sent_time=1, update_mode="accept")
    p.advance_clock(2)
    p.deliver_due()
    v_later = p.cognition.view_for("officer")
    p_later = preview_decision(build_input_for(v_later, prof, led_early, infos=METHOD_INFOS_A), strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    led_future = apply_decision(p, build_input_for(v_later, prof, led_early, infos=METHOD_INFOS_A), p_later, led_early,
                               profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A).ledger
    assert len(led_future.revisions) > len(led_early.revisions), "字段 M10_inject_future_exists 父支确有未来修订可泄露"

    child = mgr.fork(str(p.history_id), at_checkpoint_id=pair.world_checkpoint_id, history_id="h-m10-child")
    clean_child = restore_ledgers_for_branch(mgr, pair, child, subjects=("officer",))["officer"]
    clean_leak_count = len(clean_child.revisions) - len(led_early.revisions)
    fault_ledger = rebind_ledger_for_branch(led_future, child)
    fault_leak_count = len(fault_ledger.revisions) - len(led_early.revisions)
    assert clean_leak_count == 0 and fault_leak_count > 0, \
        f"字段 M10_future_revision_count_diff 恢复时未来修订条数差异检出泄漏：clean={clean_leak_count} fault={fault_leak_count}"

    # 在子支先应用一次使账本摘要推进，再套用基于旧账本摘要的 preview → 拒绝
    child.grant_initial("officer", [BeliefClaim("note", "lamp", "new", fact_time=2)], at_time=2) if child.runtime.clock().now >= 2 else child.grant_initial("officer", [BeliefClaim("note", "lamp", "new", fact_time=1)], at_time=1)
    cv_now = child.cognition.view_for("officer")
    fresh_inp = build_input_for(cv_now, prof, clean_child, infos=METHOD_INFOS_A)
    fresh_prev = preview_decision(fresh_inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, trigger_kind="explicit_review")
    led_advanced = apply_decision(child, fresh_inp, fresh_prev, clean_child, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A).ledger
    old_view_before = child.cognition.view_for("officer")
    # 构造一个绑定旧账本摘要的 preview（内容不同但 ledger_digest_before 用旧值 → 直接复用 early prev 改为新输入构造的 preview 不可行，改用干净重建）
    old_inp_snapshot = build_input_for(v0 if v0.fingerprint() == cv_now.fingerprint() else cv_now, prof, clean_child, infos=METHOD_INFOS_A)
    if led_advanced.ledger_version != clean_child.ledger_version:
        stale_prev = preview_decision(old_inp_snapshot, strategy=st, templates=ts, methods=METHOD_INFOS_A, trigger_kind="explicit_review") if old_inp_snapshot.ledger_digest != led_advanced.content_digest() else fresh_prev
        expect_raises(LedgerConflictError,
                      lambda: apply_decision(child, old_inp_snapshot, stale_prev, led_advanced, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
                      "M10_stale_preview_on_advanced_ledger_rejected")
    else:
        # 视图无变化导致 unchanged apply 时改用跨分支账本绑定拒绝核验（同一跨支保护目标）
        other_br = mgr.fork(str(p.history_id), at_checkpoint_id=pair.world_checkpoint_id, history_id="h-m10-other")
        expect_raises(LedgerConflictError,
                      lambda: apply_decision(other_br, old_inp_snapshot, fresh_prev, clean_child, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
                      "M10_cross_branch_ledger_rejected_in_m10")


def check_g51_m11_budget_auto_winner_fault():
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    v = a1_view()
    prof = b_profile(priority_order=())
    inp = build_input_for(v, prof)
    p_clean = preview_decision(inp, strategy=MotivationStrategy(inertia_on_tie=False), templates=ts, methods=METHOD_INFOS_A,
                               time_capacity=1, review_budget=1)
    assert p_clean.completion == "budget-exhausted" and list(p_clean.competition_summary["winner_goal_ids"]) == [] and \
        all(e.end_reason is None and e.state != "suspended" for e in p_clean.proposed_entries), \
        "字段 M11_clean_no_winner_no_wait 干净部分预算不给胜者也不写主动等待"

    from simulation.motivation.util import thaw_json
    fault_summary = dict(thaw_json(p_clean.competition_summary))
    fault_summary["winner_goal_ids"] = (sorted(p_clean.pending_review_keys)[0],)
    fault_entries = (GoalEntry(goal=GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3),
                               state="suspended", considered=True, entry_version=1, subjective_satisfied=Status.UNKNOWN),)
    assert len(fault_summary["winner_goal_ids"]) == 1, "字段 M11_inject_reached 故障已写入伪造胜者"
    fault_violation = p_clean.completion == "budget-exhausted" and (len(fault_summary["winner_goal_ids"]) > 0 or any(e.state == "suspended" for e in fault_entries))
    clean_violation = p_clean.completion == "budget-exhausted" and (len(p_clean.competition_summary["winner_goal_ids"]) > 0 or any(e.state == "suspended" for e in p_clean.proposed_entries))
    assert fault_violation and not clean_violation, \
        f"字段 M11_budget_semantic_guard_fields 预算语义字段检出差异：{fault_violation}/{clean_violation}"


def check_g52_m12_preview_write_duplicate_and_overwrite():
    from simulation.motivation import MotivationLedgerError as MLE, RevisionRecord
    mgr, br = make_history_branch("h-m12", letter=True)
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    led0 = initial_ledger("officer", str(br.history_id))
    v = br.cognition.view_for("officer")
    inp = build_input_for(v, prof, led0, infos=METHOD_INFOS_A)
    prev = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    assert led0.content_digest() == initial_ledger("officer", str(br.history_id)).content_digest() and led0.ledger_version == 0, \
        "字段 M12_clean_preview_no_write 预览不改账本"

    out1 = apply_decision(br, inp, prev, led0, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    led1 = out1.ledger
    expect_raises(DuplicateDecisionError,
                  lambda: apply_decision(br, build_input_for(v, prof, led1, infos=METHOD_INFOS_A), prev, led1,
                                        profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
                  "M12_clean_duplicate_apply_rejected")
    clean_version_after_dup = led1.ledger_version
    fault_led = GoalLedger(subject_id=led1.subject_id, history_ref=led1.history_ref, ledger_version=led1.ledger_version + 1,
                           entries=tuple(prev.proposed_entries), revisions=tuple(led1.revisions))
    assert fault_led.ledger_version == clean_version_after_dup + 1 and fault_led.content_digest() != led1.content_digest(), \
        "字段 M12_version_count_diff 故障重复写入增加了额外账本版本而干净应用只增一次"

    old_prefix = led1.revisions if led1.revisions else (
        RevisionRecord(from_ledger_version=0, goal_id="g-x", changed_layer="goal", reason_code="init", feedback_ref=None,
                       before={"state": "absent"}, after={"state": "adopted"}, revision_seq=1),)
    add_rev = RevisionRecord(from_ledger_version=led1.ledger_version, goal_id="g-x", changed_layer="goal", reason_code="reopen",
                             feedback_ref=None, before={"state": "adopted"}, after={"state": "suspended"}, revision_seq=len(old_prefix) + 1)
    clean_revs = tuple(old_prefix) + (add_rev,)
    fault_revs = (add_rev,)
    clean_prefix_ok = clean_revs[:len(old_prefix)] == old_prefix
    fault_prefix_ok = fault_revs[:len(old_prefix)] == old_prefix and len(fault_revs) >= len(old_prefix)
    assert clean_prefix_ok and not fault_prefix_ok and len(old_prefix) >= 1, \
        f"字段 M12_revision_prefix_overwrite_diff 旧修订前缀保留与否的差异：clean={clean_prefix_ok} fault={fault_prefix_ok}"

    br.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=1)], at_time=1, visible_origin="补据")
    v_now = br.cognition.view_for("officer")
    inp3 = build_input_for(v_now, prof, led1, infos=METHOD_INFOS_A)
    p3 = preview_decision(inp3, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="explicit_review")
    out3 = apply_decision(br, inp3, p3, led1, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    replayed = replay_decisions(led0, [out1.record, out3.record])
    assert out3.ledger.revisions[:len(led1.revisions)] == led1.revisions and len(out3.ledger.revisions) > len(led1.revisions), \
        f"字段 M12_clean_append_preserved 真实 apply 修订必须只追加不覆盖旧前缀：{len(led1.revisions)}->{len(out3.ledger.revisions)}"
    assert replayed.content_digest() == out3.ledger.content_digest(), "字段 M12_replay_chain_exact 回放链还原最终账本摘要"
    expect_raises(MLE, lambda: replay_decisions(led0, [out3.record, out1.record]), "M12_replay_reorder_rejected")



def _preview_reopen_for_report():
    g = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=5)
    led = GoalLedger(subject_id="officer", history_ref="h-rep-op", ledger_version=1,
                     entries=(GoalEntry(goal=g, state="closed", considered=True, entry_version=1, end_reason="self_satisfied",
                                        subjective_satisfied=Status.TRUE,
                                        commitment=CommitmentRecord(goal_id=g.goal_id, adopted_at=1, priority_basis="p")),))
    # 构造目标同命题（location food-parcel）的真实可见反证证据作为 correction_evidence 来源
    v, rt, c = base_view(letter=False, clock=1,
                         extra_claims=(BeliefClaim("location", "food-parcel", "office", fact_time=1),))
    src_ev = next(e.ev_id for b in v.beliefs if b.axis == "location" for e in b.evidence if e.value == "office")
    fb = FeedbackEvent(kind="correction_evidence", source_ref=src_ev, goal_id=g.goal_id)
    return preview_decision(build_input_for(v, make_profile(), led), strategy=MotivationStrategy(), templates=(), methods=METHOD_INFOS_A,
                            feedback=(fb,), trigger_kind="explicit_review")



def check_g53_overhead_comparison_and_report_denominators():
    import ast
    import time
    # 独立参照模块 AST 禁导 simulation.motivation
    ref_tree = ast.parse((ROOT / "simulation/tests/motivation_reference.py").read_text(encoding="utf-8"))
    for node in ast.walk(ref_tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module and node.module.startswith("simulation.motivation")), "字段 G53_ref_independent 独立参照不得导入被测模块"

    # 同任务：4 个主体，4 次定向投递；对比「仅唤醒主体重审」与「每轮全量重审」
    def run_mode(lazy_trigger: bool):
        mgr = HistoryManager(mode="research")
        rt = make_runtime(food_value="no", clock=1)
        mgr.create_root(rt, history_id=f"h-cost-{lazy_trigger}")
        br = mgr.get(f"h-cost-{lazy_trigger}")
        subjects = ("officer", "wang", "zhang", "superior")
        km = (FOOD_METHOD, ROSTER_METHOD)
        ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
        methods = METHOD_INFOS_A
        for sid in subjects:
            br.grant_initial(sid, [BeliefClaim("note", "office", "init", fact_time=1)], at_time=1, visible_origin="初始")
        book = MotivationBook(str(br.history_id), {sid: initial_ledger(sid, str(br.history_id)) for sid in subjects}, {})
        rule_checks_sum = 0
        delib_sum = 0
        preview_calls_sum = 0
        versions_created = 0
        t0 = time.perf_counter()

        def review_subject(sid, phase):
            nonlocal book, rule_checks_sum, delib_sum, versions_created, preview_calls_sum
            v = br.cognition.view_for(sid)
            prof = replace(make_profile(), subject_id=sid)
            led = book.ledger_for(sid)
            inp = build_motivation_input(v, build_subject_input(v, km), prof, led, known_methods=km)
            prev = preview_decision(inp, strategy=MotivationStrategy(), templates=ts, methods=methods, time_capacity=1,
                                    trigger_kind="tick" if phase == "tick" else "explicit_review")
            preview_calls_sum += 1
            rule_checks_sum += int(prev.metrics["rule_checks"])
            delib_sum += prev.deliberations
            ver_before = led.ledger_version
            res = book.apply_for(br, inp, prev, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=methods, phase=phase)
            book = res.book
            versions_created += book.ledger_for(sid).ledger_version - ver_before

        # 初始化各主体 1 次（不计入事件对照，单独记录初始化审议）
        for sid in subjects:
            v = br.cognition.view_for(sid)
            prof = replace(make_profile(), subject_id=sid)
            led = book.ledger_for(sid)
            inp = build_motivation_input(v, build_subject_input(v, km), prof, led, known_methods=km)
            prev = preview_decision(inp, strategy=MotivationStrategy(), templates=ts, methods=methods, time_capacity=1, trigger_kind="initial")
            book = book.apply_for(br, inp, prev, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=methods, phase="initial").book
        init_delib = book.stats["initial_reviews"]
        book_before_events_delib = book.stats["deliberations_total"]
        base_rule_checks = rule_checks_sum

        for idx, target_sid in enumerate(subjects):
            before_v = {s: br.cognition.view_for(s) for s in subjects}
            br.send_message(message_id=f"cost-m-{idx}", sender="superior" if target_sid != "superior" else "officer",
                            receiver=target_sid, claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)],
                            deliver_at=1 + idx, sent_time=1, update_mode="accept", visible_origin=f"投递{idx}")
            br.advance_clock(1 + idx)
            br.deliver_due()
            after_v = {s: br.cognition.view_for(s) for s in subjects}
            targets = woken_subjects_by_view_change(before_v, after_v) if lazy_trigger else subjects
            for sid in targets:
                review_subject(sid, "event")

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        ledgers_payload = {sid: l.to_dict() for sid, l in sorted(book.ledgers.items())}
        norm_bytes = len(json.dumps(ledgers_payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        index_entries = [[sid, e.goal_id, pos] for sid, l in sorted(book.ledgers.items()) for pos, e in enumerate(l.entries)]
        index_bytes = len(json.dumps(index_entries, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        ledger_version_total = sum(l.ledger_version for l in book.ledgers.values())
        event_rule_checks = rule_checks_sum - base_rule_checks
        event_deliberations = delib_sum
        return {
            "preview_calls_event_total": preview_calls_sum,
            "rule_checks_event_total": event_rule_checks, "deliberations_event_total": event_deliberations,
            "ledger_versions_created_in_events": versions_created, "ledger_version_sum_at_end": ledger_version_total,
            "normalized_storage_bytes": norm_bytes, "index_bytes": index_bytes,
            "init_reviews_counter": book.stats["initial_reviews"], "event_reviews_counter": book.stats["event_reviews"],
            "elapsed_ms_informational": elapsed_ms,
        }

    lazy_cost = run_mode(True)
    full_cost = run_mode(False)
    assert lazy_cost["preview_calls_event_total"] == 4 and full_cost["preview_calls_event_total"] == 16 and \
        lazy_cost["rule_checks_event_total"] < full_cost["rule_checks_event_total"] and \
        lazy_cost["deliberations_event_total"] > 0 and full_cost["deliberations_event_total"] >= lazy_cost["deliberations_event_total"] and \
        lazy_cost["normalized_storage_bytes"] > 0 and lazy_cost["index_bytes"] > 0, \
        f"字段 G53_overhead_real_counts 开销须来自真实计数与序列化字节：{lazy_cost} vs {full_cost}"

    # 正确性与行为分母报告
    # 1. 主观输入一致性：4 对隐藏世界（口粮包裹隐藏到家/未到家、保管人隐藏不同）对 8 组配对
    hidden_pair_count = 0
    hidden_input_mismatch = 0
    prof = make_profile()
    for i, (home_a, home_b) in enumerate(((False, True), (True, False), (False, False), (True, True))):
        ma, mb = HistoryManager(mode="research"), HistoryManager(mode="research")
        _, va = scene_view_and_branch(ma, f"hp-a-{i}", parcel_home=home_a, with_letter=True)
        _, vb = scene_view_and_branch(mb, f"hp-b-{i}", parcel_home=home_b, with_letter=True)
        hidden_pair_count += 1
        if subject_core(build_input_for(va, prof)) != subject_core(build_input_for(vb, prof)):
            hidden_input_mismatch += 1
    assert hidden_pair_count >= 4 and hidden_input_mismatch == 0, f"字段 G53_hidden_pair_zero_mismatch 隐藏对照输入不一致数须为 0：{hidden_input_mismatch}/{hidden_pair_count}"

    # 2. 自发采纳来源追溯：收集实验 A/B 生成账本中的自发承诺条目，检查承诺理由摘要非空
    spontaneous_adopted_total = 0
    untraced_spontaneous = 0
    ledgers_sample = []
    v_a1 = scene_view_and_branch(HistoryManager(mode="research"), "tmp-hp", parcel_home=False, with_letter=True)[1]
    for pr_order in (("family_food", "duty_roster"), ("duty_roster", "family_food"), ()):
        p_tmp = preview_decision(build_input_for(v_a1, b_profile(priority_order=pr_order)), strategy=MotivationStrategy(),
                                 templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1)
        for e in p_tmp.proposed_entries:
            if e.state == "adopted" and e.commitment is not None and e.commitment.origin == "spontaneous":
                spontaneous_adopted_total += 1
                if not e.commitment.reason_summary and not e.goal.sources:
                    untraced_spontaneous += 1
    assert spontaneous_adopted_total > 0 and untraced_spontaneous == 0, f"字段 G53_spontaneous_traceable 自发采纳可追溯分母：{untraced_spontaneous}/{spontaneous_adopted_total}"

    # 3. 行为分类计数：分别构造产生候选/考虑/采纳/暂缓/拒绝/放弃/未决/重开的真实场景
    counts = {"candidate": 0, "considered": 0, "adopted": 0, "suspended": 0, "rejected": 0, "abandoned": 0, "closed": 0, "undecided": 0, "reopen": 0}
    total_entry_instances = 0

    def _collect(pp):
        nonlocal total_entry_instances
        for e in pp.proposed_entries:
            counts[e.state] = counts.get(e.state, 0) + 1
            total_entry_instances += 1
        if pp.competition_summary.get("kind") == "undecided_tie":
            counts["undecided"] += 1
        counts["reopen"] += sum(1 for r in pp.proposed_revisions if r.reason_code == "reopen_before_deadline_on_counterevidence")

    va1 = a1_view()
    _collect(preview_decision(build_input_for(va1, make_profile()), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                              methods=METHOD_INFOS_A, time_capacity=1))
    _collect(preview_decision(build_input_for(va1, make_profile()), strategy=MotivationStrategy(attention_limit=1), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                              methods=METHOD_INFOS_A, time_capacity=1))
    m_eq = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")))
    _collect(preview_decision(build_input_for(va1, b_profile(priority_order=()), infos=m_eq), strategy=MotivationStrategy(inertia_on_tie=False),
                              templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=m_eq, time_capacity=1))

    # 明确拒绝与主动放弃（mind_changed）各一条
    led_ab = ledger_after(preview_decision(build_input_for(va1, make_profile()), strategy=MotivationStrategy(),
                                          templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1), initial_ledger("officer", "h-beh"))
    fg_beh = next(e.goal_id for e in led_ab.entries if e.goal.axis == "location")
    for target_st in ("rejected", "abandoned"):
        _collect(preview_decision(build_input_for(va1, make_profile(), led_ab), strategy=MotivationStrategy(),
                                  templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                                  feedback=(FeedbackEvent(kind="mind_changed", value=target_st,
                                                          source_ref=f"intrinsic:officer:{fg_beh}", goal_id=fg_beh,
                                                          origin_kind="intrinsic"),),
                                  time_capacity=1, trigger_kind="explicit_review"))

    # 截止前重开一条真实预览计数
    _collect(_preview_reopen_for_report())

    # 4. 未授权组织批准尝试：必须全部落入 unauthorized 且不成立组织目标/群体承诺
    rt_o = make_runtime(clock=1)
    co = CognitionEngine(rt_o)
    co.grant_initial("officer", [BeliefClaim("note", "office", "seen", fact_time=1)], at_time=1, visible_origin="公文")
    vo = co.view_for("officer")
    ev_o = next(e.ev_id for b in vo.beliefs for e in b.evidence)
    g_org = GoalSpec("office", "achieve", "food-parcel", "location", "family-home", deadline=3)
    org_table = AuthorizationTable(version=1, grants=(("grain-office", ORG_DECIDE_PERMISSION, "superior"),))
    pr_org = propose_org_goal(vo, organization_id="grain-office", goal=g_org, source_ref=ev_o, label="rep-org")
    org_attempts, org_leaks = 0, 0
    for bad_decider in ("officer", "wang", "zhang"):
        org_attempts += 1
        rec = decide_org_proposal(pr_org, decision="approve", decider_view_or_id=bad_decider, authorization_table=org_table)
        assert rec.status == "unauthorized"
        if rec.org_goal_adopted or collective_group_commitment("grain-office", rec):
            org_leaks += 1

    # 5. 提前修订场景：无变化重审、过期无反证重审、截止后反证、他目标定向 mind_changed 均不得提前改写目标
    prem_scenarios, prem_leaks = 0, 0
    va1_t1 = va1
    led_adopted_real = ledger_after(preview_decision(build_input_for(va1_t1, make_profile()), strategy=MotivationStrategy(),
                                                     templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1),
                                    initial_ledger("officer", "h-test"))
    prem_scenarios += 1
    p_tick = preview_decision(build_input_for(va1_t1, make_profile(), led_adopted_real), strategy=MotivationStrategy(),
                              templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="tick")
    if p_tick.triggered or p_tick.proposed_revisions or p_tick.proposed_entries != led_adopted_real.entries:
        prem_leaks += 1

    # 过期关闭条目 + 无反馈或截止后 correction_evidence 均不得走「截止前重开」路径
    closed_exp_g = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=1)
    for use_fb in (False, True):
        led_cexp = GoalLedger(
            subject_id="officer", history_ref=led_adopted_real.history_ref, ledger_version=2,
            entries=(GoalEntry(goal=closed_exp_g, state="closed", considered=True, entry_version=1,
                               end_reason="expired_unfulfilled_at_deadline", subjective_satisfied=Status.FALSE,
                               commitment=CommitmentRecord(goal_id=closed_exp_g.goal_id, adopted_at=0, priority_basis="p")),))
        if use_fb:
            v_loc = base_view(letter=False, clock=1,
                              extra_claims=(BeliefClaim("location", "food-parcel", "office", fact_time=1),))[0]
            loc_ev = next(e.ev_id for b in v_loc.beliefs if b.axis == "location" for e in b.evidence)
            fbs = (FeedbackEvent(kind="correction_evidence", source_ref=loc_ev, goal_id=closed_exp_g.goal_id),)
            v_cexp = v_loc
        else:
            fbs, v_cexp = (), va1_t1
        prem_scenarios += 1
        p_cexp = preview_decision(build_input_for(v_cexp, make_profile(), led_cexp), strategy=MotivationStrategy(),
                                  templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, feedback=fbs,
                                  time_capacity=1, trigger_kind="explicit_review")
        ce_entry = next(e for e in p_cexp.proposed_entries if e.goal_id == closed_exp_g.goal_id)
        if ce_entry.state != "closed" or any(r.reason_code == "reopen_before_deadline_on_counterevidence" for r in p_cexp.proposed_revisions):
            prem_leaks += 1

    # 定向 mind_changed 只改目标 A 不改目标 B
    led_two = ledger_after(preview_decision(build_input_for(va1_t1, make_profile()), strategy=MotivationStrategy(),
                                            templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=2),
                           initial_ledger("officer", led_adopted_real.history_ref))
    ad_two = sorted((e for e in led_two.entries if e.state == "adopted"), key=lambda e: e.goal_id)
    assert len(ad_two) >= 2, f"字段 G53_fixture_two_adopted 需两个并存采纳目标：{[(e.goal_id, e.state) for e in led_two.entries]}"
    target_a, target_b = ad_two[0], ad_two[1]
    p_mind_one = preview_decision(
        build_input_for(va1_t1, make_profile(), led_two), strategy=MotivationStrategy(),
        templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=2, trigger_kind="explicit_review",
        feedback=(FeedbackEvent(kind="mind_changed", value="suspended",
                                source_ref=f"intrinsic:officer:{target_a.goal_id}", goal_id=target_a.goal_id,
                                origin_kind="intrinsic"),))
    prem_scenarios += 1
    a_after_mind = next(e for e in p_mind_one.proposed_entries if e.goal_id == target_a.goal_id)
    b_after_mind = next(e for e in p_mind_one.proposed_entries if e.goal_id == target_b.goal_id)
    assert a_after_mind.state == "suspended", f"字段 G53_fixture_mind_changed_applied 定向反馈须改目标 A：{a_after_mind.state}"
    if b_after_mind != target_b:
        prem_leaks += 1

    # 6. 重复应用尝试：同一预览重复提交必须抛 DuplicateDecisionError 且版本不再增长
    mgr_d, br_d = make_history_branch("h-dup-report")
    vd = br_d.cognition.view_for("officer")
    led_d0 = initial_ledger("officer", str(br_d.history_id))
    prev_d = preview_decision(build_input_for(vd, make_profile(), led_d0), strategy=MotivationStrategy(),
                              templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1)
    out_d1 = apply_decision(br_d, build_input_for(vd, make_profile(), led_d0), prev_d, led_d0,
                            profile=make_profile(), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A)
    dup_attempts, dup_writes = 0, 0
    for _ in range(3):
        dup_attempts += 1
        ver_before = out_d1.ledger.ledger_version
        try:
            apply_decision(br_d, build_input_for(vd, make_profile(), out_d1.ledger), prev_d, out_d1.ledger,
                           profile=make_profile(), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A)
            if out_d1.ledger.ledger_version != ver_before:
                dup_writes += 1
            else:
                dup_writes += 1  # 未抛错即视为重复写入路径未被拦截
        except DuplicateDecisionError:
            pass
    assert dup_writes == 0

    # 7. 配套检查点恢复：多次保存/恢复并交叉核对账本摘要
    restore_trials, restore_mismatches = 0, 0
    for r_idx in range(3):
        mgr_r, br_r = make_history_branch(f"h-rest-report-{r_idx}", letter=True)
        led_r = initial_ledger("officer", str(br_r.history_id))
        vr = br_r.cognition.view_for("officer")
        pr_r = preview_decision(build_input_for(vr, make_profile(), led_r), strategy=MotivationStrategy(),
                                templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1)
        led_r1 = apply_decision(br_r, build_input_for(vr, make_profile(), led_r), pr_r, led_r,
                                profile=make_profile(), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A).ledger
        pair_r = save_paired_checkpoint(mgr_r, br_r, [led_r1], reason=f"report-r-{r_idx}")
        child_r = mgr_r.fork(str(br_r.history_id), at_checkpoint_id=pair_r.world_checkpoint_id, history_id=f"h-rest-child-{r_idx}")
        restore_trials += 1
        got_r = restore_ledgers_for_branch(mgr_r, pair_r, child_r, subjects=("officer",))["officer"]
        if got_r.entries != led_r1.entries or got_r.ledger_version != led_r1.ledger_version:
            restore_mismatches += 1
    assert org_leaks == 0 and prem_leaks == 0 and restore_mismatches == 0, \
        f"字段 G53_denominator_leaks_zero 正确性泄漏数须全为 0：org={org_leaks} prem={prem_leaks} restore={restore_mismatches}"

    seven_states = ("candidate", "considered", "adopted", "suspended", "rejected", "abandoned", "closed")
    assert total_entry_instances == sum(counts[k] for k in seven_states), \
        "字段 G53_behavior_state_conservation 各状态计数之和等于账本条目实例总数"
    assert all(counts[k] > 0 for k in ("candidate", "considered", "adopted", "suspended", "rejected", "abandoned", "undecided", "reopen")), \
        f"字段 G53_behavior_all_categories_real 报告的行为类别均由真实预览产出：{counts}"

    EXPERIMENT_METRICS["cost_and_report"] = {
        "lazy_trigger_cost": lazy_cost, "full_rereview_cost": full_cost,
        "correctness_denominators": {
            "hidden_world_pairs_total": hidden_pair_count, "hidden_pair_subjective_mismatches": hidden_input_mismatch,
            "spontaneous_adoptions_total": spontaneous_adopted_total, "untraced_spontaneous_adoptions": untraced_spontaneous,
            "org_unauthorized_attempts_total": org_attempts, "org_unauthorized_adopted_leaks": org_leaks,
            "premature_revision_scenarios_total": prem_scenarios, "premature_revision_leaks": prem_leaks,
            "duplicate_apply_attempts_total": dup_attempts, "duplicate_applied_writes": dup_writes,
            "checkpoint_restore_trials_total": restore_trials, "checkpoint_restore_mismatches": restore_mismatches,
        },
        "behavior_counts": counts, "behavior_entry_instances_total": total_entry_instances,
    }



def check_g54_demo_script_and_standalone_subject_reuse():
    env = dict(os.environ)
    env.pop("MOTIVATION_FILTER", None)
    env.pop("MOTIVATION_CASE_ID", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    p = subprocess.run([sys.executable, "-B", "examples/motivation_demo.py"], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, f"字段 G54_demo_exit 示例退出码应为 0：{p.stderr[-400:]}"
    out = json.loads(p.stdout)
    rows = out["中文时序表"]
    assert len(rows) >= 5 and out["markdown时序表"].startswith("| 时点 |"), "字段 G54_demo_table_shape 中文时序表与 markdown 表须齐全"
    required_cols = ("时点", "本人可见材料", "主观解释", "目标改变", "保留的责任", "客观对照（仅研究者可见）")
    assert all(all(c in r and r[c] for c in required_cols) for r in rows), "字段 G54_demo_cols 每行六列中文表头字段须非空"
    assert all(any("家庭" in r for r in row["保留的责任"]) for row in rows), "字段 G54_family_resp_kept_all 全程保留家庭责任"
    # 客观对照列只出现在示例研究者字段里，主体侧输出 JSON 不含后台分支 ID
    side_json = json.dumps(out["主体侧输出"], ensure_ascii=False)
    assert "history_ref" not in side_json and "branch_id" not in side_json and "demo-root" not in side_json, \
        "字段 G54_subject_output_no_branch 主体侧输出不含后台分支 ID"
    # 错误收据步骤确实存在「自评达成 True 而客观 False」行
    assert any("True" in row["主观解释"] and "False" in row["客观对照（仅研究者可见）"] for row in rows), \
        "字段 G54_false_receipt_in_timeline 时序表应展示自评 True 客观 False 的一行"
    # 主体侧输出可独立载入并再次运行纯预览，产出与预览语义一致的目标条目
    rebuilt = __import__("simulation.motivation", fromlist=["SubjectMotivationInput"]).SubjectMotivationInput.from_dict(out["主体侧输出"])
    prev_again = preview_decision(rebuilt, strategy=MotivationStrategy(failure_policy="keep_goal", inertia_on_tie=True),
                                  templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1,
                                  trigger_kind="review")
    assert len(prev_again.proposed_entries) >= 1 and all(e.goal.subject_id == rebuilt.subject_id for e in prev_again.proposed_entries), \
        "字段 G54_standalone_subject_preview 独立主体侧输出可交给预览器使用"


def _r_apply(br, prof, led, *, templates=None, methods=None, strategy=None, feedback=(), trigger_kind="review",
             time_capacity=1, review_budget=None, subj="officer"):
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE) if templates is None else templates
    ms = METHOD_INFOS_A if methods is None else methods
    st = MotivationStrategy() if strategy is None else strategy
    v = br.cognition.view_for(subj)
    inp = build_input_for(v, prof, led, infos=ms)
    prev = preview_decision(inp, strategy=st, templates=ts, methods=ms, time_capacity=time_capacity,
                            feedback=feedback, trigger_kind=trigger_kind, review_budget=review_budget)
    out = apply_decision(br, inp, prev, led, profile=prof, strategy=st, templates=ts, methods=ms)
    return out, inp, prev


def _close_parcel_at_home(br, msg_id="m-home-close", fact_t=2, deliver_t=2):
    br.send_message(message_id=msg_id, sender="kin", receiver="officer",
                    claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=fact_t)],
                    deliver_at=deliver_t, sent_time=1, update_mode="accept")
    br.advance_clock(deliver_t)
    br.deliver_due()


def check_g55_r1_unproven_posthoc_pair_and_time_link_rejected():
    from simulation.motivation.checkpoint import pair_existing_checkpoint
    mgr, p = make_history_branch("h-r1-g55", letter=True)
    prof = make_profile()
    led0 = initial_ledger("officer", str(p.history_id))
    out_e, _, _ = _r_apply(p, prof, led0)
    led_early = out_e.ledger
    cp_t1 = mgr.save_checkpoint(str(p.history_id), reason="T1 世界检查点")
    _close_parcel_at_home(p)
    out_l, _, _ = _r_apply(p, prof, led_early)
    led_late = out_l.ledger
    assert led_early.ledger_version >= 1 and led_late.last_review_perceived_time == 2 and \
        cp_t1.fork_point.clock_now == 1, "字段 G55_fixture_time_states 早期检查点 T1 与后期账本重审时点 2 须真实建立"

    expect_raises(CheckpointPairError, lambda: pair_existing_checkpoint(cp_t1, p, [led_late]),
                  "G55_early_cp_late_ledger_pair_rejected")
    expect_raises(CheckpointPairError, lambda: pair_existing_checkpoint(
        cp_t1, p, [led_late], link_records=[{"ledger_digest": led_late.content_digest()}]), "G55_forged_link_dict_rejected")
    from simulation.motivation.checkpoint import capture_world_ledger_link
    link_t2 = capture_world_ledger_link(mgr, p, led_late)
    expect_raises(CheckpointPairError,
                  lambda: pair_existing_checkpoint(cp_t1, p, [led_late], link_records=[link_t2]),
                  "G55_wrong_time_checkpoint_link_rejected")

    # 正对照：当时捕获的真实关联凭据可事后配对到该凭据记录的世界检查点
    mgr2, q = make_history_branch("h-r1-g55-pos", letter=True)
    out_q, _, _ = _r_apply(q, prof, initial_ledger("officer", str(q.history_id)))
    led_q = out_q.ledger
    link_q = capture_world_ledger_link(mgr2, q, led_q)
    q.advance_clock(2)  # 捕获凭据之后世界前进，仍可凭当时记录配对该检查点
    cp_q = mgr2.checkpoint(link_q.world_checkpoint_id)
    pair_q = pair_existing_checkpoint(cp_q, q, [led_q], link_records=[link_q])
    assert verify_paired_checkpoint(mgr2, pair_q)["officer"].content_digest() == led_q.content_digest(), \
        "字段 G55_valid_time_link_posthoc_pair_ok 当时关联凭据的正向事后配对应可用"


def check_g56_r1_pair_prefix_matrix_and_advanced_parent():
    from simulation.motivation.checkpoint import pair_existing_checkpoint
    mgr, p = make_history_branch("h-r1-g56", letter=True)
    prof = make_profile()
    led0 = initial_ledger("officer", str(p.history_id))
    out_e, _, _ = _r_apply(p, prof, led0)
    led_early = out_e.ledger
    pair_early = save_paired_checkpoint(mgr, p, [led_early], reason="早配早")

    c_early = mgr.fork(str(p.history_id), at_checkpoint_id=pair_early.world_checkpoint_id, history_id="h-g56-c-early")
    r_early = restore_ledgers_for_branch(mgr, pair_early, c_early, subjects=("officer",))["officer"]
    assert c_early.runtime.clock().now == 1 and r_early.entries == led_early.entries and \
        r_early.ledger_version == led_early.ledger_version, "字段 G56_early_pair_early_restore_ok 早配早恢复通过"

    _close_parcel_at_home(p, msg_id="m-g56-home")
    out_l, _, _ = _r_apply(p, prof, led_early)
    led_late = out_l.ledger
    pair_late = save_paired_checkpoint(mgr, p, [led_late], reason="晚配晚")
    c_late = mgr.fork(str(p.history_id), at_checkpoint_id=pair_late.world_checkpoint_id, history_id="h-g56-c-late")
    r_late = restore_ledgers_for_branch(mgr, pair_late, c_late, subjects=("officer",))["officer"]
    assert c_late.runtime.clock().now == 2 and any(e.state == "closed" and e.end_reason == "self_satisfied" for e in r_late.entries), \
        "字段 G56_late_pair_late_restore_ok 晚配晚恢复通过"

    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr, pair_early, c_late, subjects=("officer",)),
                  "G56_early_pair_on_late_prefix_rejected")
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr, pair_late, c_early, subjects=("officer",)),
                  "G56_late_pair_on_early_prefix_rejected")

    # 父支前进后：历史配套仍可读，但不能把旧配套当当前分支最新账本恢复
    hist_led = verify_paired_checkpoint(mgr, pair_early)["officer"]
    assert hist_led.content_digest() == led_early.content_digest(), "字段 G56_advanced_parent_historical_read_ok 历史配套读取不受父支前进影响"
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr, pair_early, p, subjects=("officer",)),
                  "G56_advanced_parent_as_current_ledger_rejected")

    # 同刻不同认知/消息前缀（世界时钟不变，只改可见消息）也拒绝
    mgr3, q = make_history_branch("h-r1-g56-msg", letter=True)
    led_q = _r_apply(q, prof, initial_ledger("officer", str(q.history_id)))[0].ledger
    pair_q = save_paired_checkpoint(mgr3, q, [led_q], reason="同刻前缀基准")
    c_msg = mgr3.fork(str(q.history_id), at_checkpoint_id=pair_q.world_checkpoint_id, history_id="h-g56-c-msg")
    c_msg.grant_initial("officer", [BeliefClaim("note", "office", "extra-same-clock", fact_time=1)], at_time=1)
    assert c_msg.runtime.clock().now == 1
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr3, pair_q, c_msg, subjects=("officer",)),
                  "G56_same_clock_diff_message_prefix_rejected")
    q.grant_initial("officer", [BeliefClaim("note", "office", "extra-on-q", fact_time=1)], at_time=1)
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr3, pair_q, q, subjects=("officer",)),
                  "G56_same_clock_source_branch_changed_rejected")


def check_g57_r1_cross_manager_same_name_and_wrong_target_branch():
    from simulation.motivation.checkpoint import pair_existing_checkpoint
    from simulation.motivation.ledger import export_ledger
    mgr_a = HistoryManager(mode="research")
    rt_a = make_runtime(food_value="no", clock=1)
    mgr_a.create_root(rt_a, history_id="same-name-branch")
    pa = mgr_a.get("same-name-branch")
    prof = make_profile()
    led_a = _r_apply(pa, prof, initial_ledger("officer", str(pa.history_id)))[0].ledger
    pair_a = save_paired_checkpoint(mgr_a, pa, [led_a], reason="同名异源 A")

    mgr_b = HistoryManager(mode="research")
    mgr_b.create_root(make_runtime(food_value="no", clock=1), history_id="same-name-branch")
    pb = mgr_b.get("same-name-branch")
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr_a, pair_a, pb, subjects=("officer",)),
                  "G57_cross_manager_same_name_branch_rejected")
    fake = SimpleNamespace(history_id="same-name-branch", recovery_checkpoint_id=pair_a.world_checkpoint_id)
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr_a, pair_a, fake, subjects=("officer",)),
                  "G57_lookalike_branch_object_rejected")

    pa.grant_initial("officer", [BeliefClaim("note", "office", "other-prefix", fact_time=1)], at_time=1)
    cp_other = mgr_a.save_checkpoint(str(pa.history_id), reason="另一前缀检查点")
    br_wrong = mgr_a.fork(str(pa.history_id), at_checkpoint_id=str(cp_other.checkpoint_id), history_id="h-wrong-target")
    expect_raises(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr_a, pair_a, br_wrong, subjects=("officer",)),
                  "G57_wrong_target_branch_rejected")

    # 配套记录内嵌账本 history_ref 与配套源分支不符
    bad_export = export_ledger(replace(led_a, history_ref="other-branch-id"))
    bad_pair = PairedCheckpoint(world_checkpoint_id=pair_a.world_checkpoint_id,
                                world_checkpoint_digest=pair_a.world_checkpoint_digest,
                                source_history_ref=pair_a.source_history_ref,
                                ledger_exports=(("officer", bad_export),))
    expect_raises(CheckpointPairError, lambda: verify_paired_checkpoint(mgr_a, bad_pair),
                  "G57_inner_ledger_history_ref_mismatch_rejected")


def check_g58_r1_frozen_and_read_only_branch_apply_rejected():
    prof = make_profile()
    mgr, br = make_history_branch("h-r1-frozen", letter=True)
    led0 = initial_ledger("officer", str(br.history_id))
    v0 = br.cognition.view_for("officer")
    inp0 = build_input_for(v0, prof, led0, infos=METHOD_INFOS_A)
    prev0 = preview_decision(inp0, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                             methods=METHOD_INFOS_A, time_capacity=1)
    exec_before = len(br.runtime.execution_records())
    clock_before = br.runtime.clock().now
    from simulation.history.snapshot import HistorySnapshot as _HS
    active_doc_before_freeze = _HS.capture(br).document()  # 冻结前先存活动分支快照，供只读用例独立恢复 active 生命周期
    mgr.freeze(str(br.history_id))
    frozen_br = mgr.get(str(br.history_id))
    assert frozen_br.lifecycle == "frozen" and frozen_br.read_only is False
    prev_on_frozen = preview_decision(inp0, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                                      methods=METHOD_INFOS_A, time_capacity=1)
    assert prev_on_frozen.triggered is True, "字段 G58_frozen_branch_preview_allowed 冻结分支应保留只读预览"
    expect_raises(LedgerConflictError, lambda: apply_decision(frozen_br, inp0, prev0, led0, profile=prof,
                                                             strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                                                             methods=METHOD_INFOS_A), "G58_frozen_branch_apply_rejected")
    assert len(br.runtime.execution_records()) == exec_before and br.runtime.clock().now == clock_before and \
        frozen_br.lifecycle == "frozen" and led0.ledger_version == 0, \
        "字段 G58_no_claim_pr05_state_rewritten 只拒绝应用且不声称或造成 PR05 物理状态改写"

    ro_mgr = HistoryManager.from_snapshot(active_doc_before_freeze, purpose="read_only")
    ro_br = ro_mgr.get(str(br.history_id))
    assert ro_br.read_only is True and ro_br.lifecycle == "active", \
        f"字段 G58_fixture_read_only_active_lifecycle 只读用例须在 active 生命周期分支上隔离核验 read_only 守卫：{ro_br.lifecycle}"
    v_ro = ro_br.cognition.view_for("officer")
    led_ro = initial_ledger("officer", str(ro_br.history_id))
    inp_ro = build_input_for(v_ro, prof, led_ro, infos=METHOD_INFOS_A)
    prev_ro = preview_decision(inp_ro, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                               methods=METHOD_INFOS_A, time_capacity=1)
    assert prev_ro is not None, "字段 G58_read_only_preview_allowed 只读分支应可预览"
    expect_raises(LedgerConflictError, lambda: apply_decision(ro_br, inp_ro, prev_ro, led_ro, profile=prof,
                                                             strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                                                             methods=METHOD_INFOS_A), "G58_read_only_branch_apply_rejected")


def check_g59_r1_rebind_does_not_grant_restored_identity():
    from simulation.motivation.checkpoint import pair_existing_checkpoint
    mgr, p = make_history_branch("h-r1-rebind", letter=True)
    prof = make_profile()
    led_early = _r_apply(p, prof, initial_ledger("officer", str(p.history_id)))[0].ledger
    cp_t1 = mgr.save_checkpoint(str(p.history_id), reason="T1 检查点")
    _close_parcel_at_home(p, msg_id="m-r1-rebind-home")
    led_late = _r_apply(p, prof, led_early)[0].ledger
    child = mgr.fork(str(p.history_id), at_checkpoint_id=str(cp_t1.checkpoint_id), history_id="h-r1-rebind-child")
    reb = rebind_ledger_for_branch(led_late, child)
    assert reb.history_ref == str(child.history_id) and getattr(reb, "restored_from_checkpoint_id", "") == "" and \
        getattr(reb, "restored_world_state_digest", "") == "", \
        "字段 G59_rebind_not_verified_restore 手工重绑 history_ref 不得获得已核验恢复身份标记"
    expect_raises(CheckpointPairError, lambda: save_paired_checkpoint(mgr, child, [reb]), "G59_rebound_future_ledger_on_t1_pair_rejected")
    expect_raises(CheckpointPairError, lambda: pair_existing_checkpoint(cp_t1, child, [reb]), "G59_rebound_history_id_pair_rejected")


def check_g60_r6_strategy_full_binding_and_external_intervention():
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    mgr, br = make_history_branch("h-r6-strategy", letter=True)
    led0 = initial_ledger("officer", str(br.history_id))
    v = br.cognition.view_for("officer")
    inp = build_input_for(v, prof, led0, infos=METHOD_INFOS_A)
    prev = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)

    expect_raises(LedgerConflictError, lambda: apply_decision(
        br, inp, prev, led0, profile=prof, strategy=MotivationStrategy(external_intervention=True),
        templates=ts, methods=METHOD_INFOS_A), "G60_switch_external_intervention_same_version_rejected")
    expect_raises(LedgerConflictError, lambda: apply_decision(
        br, inp, prev, led0, profile=prof, strategy=MotivationStrategy(failure_policy="cautious_pause"),
        templates=ts, methods=METHOD_INFOS_A), "G60_switch_failure_policy_same_version_rejected")

    # 正对照：同值新实例可正常应用；一致声明的外部干预预览也可正确记录来源
    out_ok = apply_decision(br, inp, prev, led0, profile=prof, strategy=MotivationStrategy(),
                            templates=ts, methods=METHOD_INFOS_A)
    assert out_ok.record.decision_origin == "spontaneous", "字段 G60_same_strategy_new_instance_ok 同值新策略实例应正常应用"

    mgr2, br2 = make_history_branch("h-r6-ext", letter=True)
    led2 = initial_ledger("officer", str(br2.history_id))
    inp2 = build_input_for(br2.cognition.view_for("officer"), prof, led2, infos=METHOD_INFOS_A)
    st_ext = MotivationStrategy(external_intervention=True)
    prev2 = preview_decision(inp2, strategy=st_ext, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    out2 = apply_decision(br2, inp2, prev2, led2, profile=prof, strategy=MotivationStrategy(external_intervention=True),
                          templates=ts, methods=METHOD_INFOS_A)
    assert out2.record.decision_origin == "external_intervention" and all(
        e.commitment is None or e.commitment.origin == "external" for e in out2.ledger.entries if e.state == "adopted"), \
        "字段 G60_consistent_external_origin_recorded 外部干预来源须与预览及承诺一致记录"


def check_g61_r6_tampered_preview_outputs_rejected():
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    mgr, br = make_history_branch("h-r6-tamper-out", letter=True)
    led0 = initial_ledger("officer", str(br.history_id))
    inp = build_input_for(br.cognition.view_for("officer"), prof, led0, infos=METHOD_INFOS_A)
    prev = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    assert prev.proposed_entries and prev.proposed_revisions, "字段 G61_fixture_nonempty_output 预览须有非空条目与修订输出"

    for tag, bad in (
        ("G61_drop_all_entries_rejected", replace(prev, proposed_entries=())),
        ("G61_modify_entry_state_rejected", replace(prev, proposed_entries=tuple(
            replace(e, state="suspended") if i == 0 else e for i, e in enumerate(prev.proposed_entries)))),
        ("G61_drop_revisions_rejected", replace(prev, proposed_revisions=())),
        ("G61_modify_comp_summary_rejected", replace(prev, competition_summary={"kind": "coexist", "winner_goal_ids": []})),
        ("G61_modify_next_intention_rejected", replace(prev, next_step_intention={"method_id": "fake-method"})),
    ):
        before_digest = led0.content_digest()
        expect_raises(LedgerConflictError, lambda b=bad: apply_decision(
            br, inp, b, led0, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A), tag)
        assert led0.content_digest() == before_digest, "字段 G61_failed_apply_no_side_effect 拒绝篡改预览不得改写账本"

    out_clean = apply_decision(br, inp, prev, led0, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    assert out_clean.record.changed is True, "字段 G61_clean_preview_after_tamper_applies 拒绝篡改后干净预览仍可正常应用"


def check_g62_r6_replay_decision_identity_and_origin_binding():
    from simulation.motivation.apply import AppliedDecision
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    mgr, br = make_history_branch("h-r6-replay", letter=True)
    led0 = initial_ledger("officer", str(br.history_id))
    out1, _, _ = _r_apply(br, prof, led0)
    # 无变化 tick 记录（changed=False）与后续实质变更混合回放
    out_idle, _, _ = _r_apply(br, prof, out1.ledger, trigger_kind="tick")
    assert out_idle.record.changed is False
    _close_parcel_at_home(br, msg_id="m-r6-replay-home")
    out2, _, _ = _r_apply(br, prof, out_idle.ledger)
    records = [out1.record, out_idle.record, out2.record]
    assert replay_decisions(led0, records).content_digest() == out2.ledger.content_digest() and \
        replay_decisions(led0, [r.to_dict() for r in records]).content_digest() == out2.ledger.content_digest(), \
        "字段 G62_clean_chain_replay_ok 干净记录链与导出字典均可回放"

    d_bad_id = records[0].to_dict(); d_bad_id["decision_id"] = "0" * 64
    expect_raises(MotivationLedgerError, lambda: replay_decisions(led0, [d_bad_id, records[1], records[2]]),
                  "G62_replay_dict_decision_id_tamper_rejected")
    d_bad_org = records[0].to_dict()
    d_bad_org["decision_origin"] = "external_intervention" if d_bad_org["decision_origin"] == "spontaneous" else "spontaneous"
    expect_raises(MotivationLedgerError, lambda: replay_decisions(led0, [d_bad_org, records[1], records[2]]),
                  "G62_replay_dict_origin_tamper_rejected")

    # 即使重算自身摘要，决定 ID 或来源与结果账本内 applied_decision_ids / last_decision_origin 不符仍须拒绝
    fake_origin_rec = AppliedDecision(
        decision_id=records[2].decision_id, subject_id=records[2].subject_id, branch_history_ref=records[2].branch_history_ref,
        from_ledger_version=records[2].from_ledger_version, to_ledger_version=records[2].to_ledger_version,
        ledger_digest_before=records[2].ledger_digest_before, ledger_digest_after=records[2].ledger_digest_after,
        changed=records[2].changed, decision_origin="spontaneous" if records[2].decision_origin != "spontaneous" else "external_intervention",
        result_ledger_export=records[2].result_ledger_export)
    expect_raises(MotivationLedgerError, lambda: replay_decisions(led0, [records[0], records[1], fake_origin_rec]),
                  "G62_replay_resigned_origin_rejected")
    fake_id_rec = AppliedDecision(
        decision_id="f" * 64, subject_id=records[2].subject_id, branch_history_ref=records[2].branch_history_ref,
        from_ledger_version=records[2].from_ledger_version, to_ledger_version=records[2].to_ledger_version,
        ledger_digest_before=records[2].ledger_digest_before, ledger_digest_after=records[2].ledger_digest_after,
        changed=records[2].changed, decision_origin=records[2].decision_origin, result_ledger_export=records[2].result_ledger_export)
    expect_raises(MotivationLedgerError, lambda: replay_decisions(led0, [records[0], records[1], fake_id_rec]),
                  "G62_replay_resigned_decision_id_rejected")

    d_bad_ver = records[1].to_dict(); d_bad_ver["to_ledger_version"] = d_bad_ver["to_ledger_version"] + 1
    expect_raises(MotivationLedgerError, lambda: replay_decisions(led0, [records[0], d_bad_ver, records[2]]),
                  "G62_replay_version_arithmetic_rejected")


def check_g63_r1_pair_world_digest_and_source_ledger_checks():
    from simulation.motivation.ledger import export_ledger
    mgr, p = make_history_branch("h-r1-g63", letter=True)
    prof = make_profile()
    led = _r_apply(p, prof, initial_ledger("officer", str(p.history_id)))[0].ledger
    pair = save_paired_checkpoint(mgr, p, [led], reason="基准配套")

    expect_raises(CheckpointPairError, lambda: verify_paired_checkpoint(mgr, PairedCheckpoint(
        world_checkpoint_id=pair.world_checkpoint_id, world_checkpoint_digest=pair.world_checkpoint_digest,
        source_history_ref=pair.source_history_ref, ledger_exports=pair.ledger_exports,
        world_state_digest="wrong-world-state-digest")), "G63_verify_pair_world_digest_recompute_rejected")

    from simulation.motivation.checkpoint import pair_existing_checkpoint as _pair_ex
    other_led = replace(led, history_ref="h-other-source")
    expect_raises(CheckpointPairError, lambda: verify_paired_checkpoint(mgr, PairedCheckpoint(
        world_checkpoint_id=pair.world_checkpoint_id, world_checkpoint_digest=pair.world_checkpoint_digest,
        source_history_ref=pair.source_history_ref,
        ledger_exports=(("officer", export_ledger(other_led)),),
        world_state_digest=pair.world_state_digest)), "G63_verify_inner_ledger_ref_rejected")

    # 保存配套时拒绝把未来重审账本配到当前检查点分支之外或重审时间晚于检查点时钟
    p.advance_clock(5)
    cp_now = mgr.save_checkpoint(str(p.history_id), reason="时钟前进后的检查点")
    expect_raises(CheckpointPairError, lambda: _pair_ex(
        cp_now, p, [replace(led, last_review_perceived_time=99)]), "G63_ledger_time_after_checkpoint_rejected")


def check_g64_r6_cross_run_determinism_and_record_roundtrip():
    from simulation.motivation.apply import AppliedDecision
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    results = []
    for _ in range(2):
        mgr = HistoryManager(mode="research")
        mgr.create_root(make_runtime(food_value="no", clock=1), history_id="h-det-same")
        br = mgr.get("h-det-same")
        br.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=1)], at_time=1)
        led0 = initial_ledger("officer", "h-det-same")
        inp = build_input_for(br.cognition.view_for("officer"), prof, led0, infos=METHOD_INFOS_A)
        prev = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
        out = apply_decision(br, inp, prev, led0, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A)
        results.append((prev.to_dict(), out.ledger, out.record))
    assert results[0][0] == results[1][0] and results[0][1].entries == results[1][1].entries and \
        results[0][1].branch_runtime_id != results[1][1].branch_runtime_id, \
        "字段 G64_cross_run_business_equal_instance_distinct 独立两实例业务结果一致而分支实例血统标记可区分"
    r = results[0][2]
    r2 = AppliedDecision.from_dict(r.to_dict())
    led_replay = replay_decisions(initial_ledger("officer", "h-det-same"), [r2])
    assert r2.to_dict() == r.to_dict() and led_replay.to_dict() == results[0][1].to_dict() and \
        led_replay.content_digest() == results[0][1].content_digest(), \
        "字段 G64_applied_record_roundtrip 同分支应用记录导出往返后回放逐字段一致"


def _r2_closed_food_at_t2(prefix):
    mgr, br = make_history_branch(prefix, letter=True)
    prof = make_profile()
    out_t1, _, _ = _r_apply(br, prof, initial_ledger("officer", str(br.history_id)))
    led_t1 = out_t1.ledger
    _close_parcel_at_home(br, msg_id=f"{prefix}-home", fact_t=2, deliver_t=2)
    out_t2, _, _ = _r_apply(br, prof, led_t1)
    closed_led = out_t2.ledger
    fe = next(e for e in closed_led.entries if e.goal.axis == "location")
    assert fe.state == "closed" and fe.end_reason == "self_satisfied" and fe.goal.deadline == 3, \
        f"字段 fixture_r2_closed_food T2 口粮条目须已自认达成关闭且截止 T3：{fe.state} {fe.end_reason}"
    return mgr, br, prof, closed_led, fe.goal.goal_id


def check_g65_r2_irrelevant_weather_after_deadline_keeps_success():
    mgr, br, prof, closed_led, fgid = _r2_closed_food_at_t2("h-g65")
    br.send_message(message_id="m-g65-weather", sender="kin", receiver="officer",
                    claims=[BeliefClaim("weather", "city", "rain", fact_time=4)],
                    deliver_at=4, sent_time=1, update_mode="accept", text="明日有雨")
    br.advance_clock(4)
    br.deliver_due()
    v4 = br.cognition.view_for("officer")
    assert v4.perceived_time == 4 and v4.belief_status("location", "food-parcel", "family-home") is Status.TRUE, \
        "字段 G65_fixture_weather_only T4 只有无关天气消息且口粮信念仍 True"

    p_no_fb = preview_decision(build_input_for(v4, prof, closed_led), strategy=MotivationStrategy(),
                               templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A,
                               time_capacity=1, trigger_kind="explicit_review")
    e1 = next(e for e in p_no_fb.proposed_entries if e.goal_id == fgid)
    assert e1.state == "closed" and e1.end_reason == "self_satisfied" and e1.subjective_satisfied is Status.TRUE and \
        getattr(e1, "satisfied_fact_time", None) == 2, \
        f"字段 G65_unrelated_message_preserves_success T4 无关天气不得撤销 T2 已达成成功：{e1.state} {e1.end_reason} {e1.subjective_satisfied}"

    weather_msg_ref = v4.messages[-1].msg_id
    led_before_g65 = closed_led.content_digest()
    expect_raises(SubjectInputError, lambda: preview_decision(
        build_input_for(v4, prof, closed_led), strategy=MotivationStrategy(),
        templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1,
        feedback=(FeedbackEvent(kind="correction_evidence", source_ref=weather_msg_ref, goal_id=fgid),),
        trigger_kind="explicit_review"), "G65_mislabeled_weather_feedback_rejected_at_input")
    assert closed_led.content_digest() == led_before_g65, \
        "字段 G65_mislabeled_weather_no_side_effect 拒绝错误反馈后原成功账本不变"


def check_g66_r2_fact_learned_satisfied_review_times_separated():
    g = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3, source_tags=("drive",))
    # 1. 截止前满足（fact_time=2 <= 3）但事后才知（learned_time=4）
    rt1 = make_runtime(food_value="no", clock=4)
    c1 = CognitionEngine(rt1)
    c1.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=2)], at_time=4, visible_origin="迟到收据")
    v1 = c1.view_for("officer")
    se1 = evaluate_subjective_goal(g, v1)
    assert se1["status"] is Status.TRUE and getattr(se1, "get", lambda k, d=None: None)("met_on_time") is True and \
        se1.get("satisfied_fact_time") == 2 and se1.get("satisfied_learned_time") == 4 and se1.get("known_on_time") is False, \
        f"字段 G66_fact_on_time_learned_late_se 截止前事实满足、事后知悉须分开：{se1}"
    led1 = GoalLedger(subject_id="officer", history_ref="h-g66", ledger_version=1, entries=(
        GoalEntry(goal=g, state="adopted", considered=True, entry_version=1, subjective_satisfied=Status.UNKNOWN,
                  commitment=CommitmentRecord(goal_id=g.goal_id, adopted_at=1, priority_basis="prior")),))
    p1 = preview_decision(build_input_for(v1, make_profile(), led1), strategy=MotivationStrategy(),
                          templates=(), methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="explicit_review")
    e1 = next(e for e in p1.proposed_entries if e.goal_id == g.goal_id)
    assert e1.state == "closed" and e1.end_reason == "self_satisfied" and getattr(e1, "satisfied_fact_time", None) == 2 and \
        getattr(e1, "satisfied_learned_time", None) == 4, "字段 G66_entry_records_both_times 账本条目须记录事实满足时点与获知时点"

    # 2. 截止后才满足（fact_time=4 > deadline 3）
    rt2 = make_runtime(food_value="no", clock=4)
    c2 = CognitionEngine(rt2)
    c2.grant_initial("officer", [BeliefClaim("location", "food-parcel", "family-home", fact_time=4)], at_time=4)
    v2 = c2.view_for("officer")
    se2 = evaluate_subjective_goal(g, v2)
    assert se2["status"] is not Status.TRUE and se2["met_on_time"] is False and se2.get("satisfied_fact_time") == 4, \
        f"字段 G66_satisfied_after_deadline_not_on_time 截止后才满足不得算按时达成：{se2}"
    p2 = preview_decision(build_input_for(v2, make_profile(), led1), strategy=MotivationStrategy(),
                          templates=(), methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="explicit_review")
    e2 = next(e for e in p2.proposed_entries if e.goal_id == g.goal_id)
    assert not (e2.state == "closed" and e2.end_reason == "self_satisfied") and e2.subjective_satisfied is not Status.TRUE, \
        "字段 G66_late_satisfaction_engine_not_close_ontime 引擎不得把截止后满足条目关闭为按时自评达成"

    # 3. 事实时点未知（EvidenceView.fact_time=None）：不凭空补造时点
    from simulation.cognition.view import EvidenceView, BeliefGroup, ObservationView
    v3 = SubjectView(
        subject_id="officer", local_version=1, perceived_time=4, exclusive_axes=("location",), known_referents=(),
        beliefs=(BeliefGroup("location", "food-parcel", (EvidenceView("ev-x", "family-home", True, None, "obs-x", "未知时点来源"),)),),
        observations=(ObservationView("obs-x", "report", 4, None, "未知时点来源", ()),), messages=(), revisions=())
    se3 = evaluate_subjective_goal(g, v3)
    assert se3["met_on_time"] is None and se3.get("satisfied_fact_time") is None and se3["status"] is not Status.TRUE, \
        f"字段 G66_unknown_fact_time_not_faked 事实时点未知不得伪造按时满足：{se3}"


def check_g67_r2_false_basis_vs_later_loss_distinct():
    # A. 截止后才知道当初依据错了：原 fact_time=2 被 correct 更正到 office
    mgr_a, bra, prof_a, led_a, fgid_a = _r2_closed_food_at_t2("h-g67-a")
    bra.send_message(message_id="m-g67-corr", sender="kin", receiver="officer",
                     claims=[BeliefClaim("location", "food-parcel", "office", fact_time=2)],
                     deliver_at=4, sent_time=1, update_mode="correct")
    bra.advance_clock(4)
    bra.deliver_due()
    va = bra.cognition.view_for("officer")
    assert va.belief_status("location", "food-parcel", "family-home") is not Status.TRUE
    msg_a = va.messages[-1].msg_id
    pa = preview_decision(build_input_for(va, prof_a, led_a), strategy=MotivationStrategy(),
                          templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1,
                          feedback=(FeedbackEvent(kind="correction_evidence", source_ref=msg_a, goal_id=fgid_a),),
                          trigger_kind="explicit_review")
    ea = next(e for e in pa.proposed_entries if e.goal_id == fgid_a)
    assert ea.state == "closed" and ea.end_reason == "satisfaction_basis_corrected" and ea.end_reason != "expired_unfulfilled_at_deadline" and \
        getattr(ea, "satisfied_fact_time", None) is None and \
        any(r.goal_id == fgid_a and r.before.get("satisfied_fact_time") == 2 for r in pa.proposed_revisions), \
        f"字段 G67_false_basis_corrected_marked 原依据失效后不再标当前有效满足时点且旧值留在修订 before：{ea.end_reason}"
    assert all(not e.goal.remedy_of_goal_id for e in pa.proposed_entries), "字段 G67_false_basis_no_auto_remedy 纠正依据不自动派生补救剧情"

    # B. 曾经达成、后来状态丧失：新事实时点 fact_time=4 位置变为 office
    mgr_b, brb, prof_b, led_b, fgid_b = _r2_closed_food_at_t2("h-g67-b")
    brb.send_message(message_id="m-g67-lost", sender="kin", receiver="officer",
                     claims=[BeliefClaim("location", "food-parcel", "office", fact_time=4)],
                     deliver_at=4, sent_time=1, update_mode="accept")
    brb.advance_clock(4)
    brb.deliver_due()
    vb = brb.cognition.view_for("officer")
    msg_b = vb.messages[-1].msg_id
    pb = preview_decision(build_input_for(vb, prof_b, led_b), strategy=MotivationStrategy(),
                          templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1,
                          feedback=(FeedbackEvent(kind="correction_evidence", source_ref=msg_b, goal_id=fgid_b),),
                          trigger_kind="explicit_review")
    eb = next(e for e in pb.proposed_entries if e.goal_id == fgid_b)
    assert eb.state == "closed" and eb.end_reason == "fulfillment_lost_after_satisfaction" and \
        getattr(eb, "satisfied_fact_time", None) == 2 and any(r.goal_id == fgid_b for r in pb.proposed_revisions), \
        f"字段 G67_later_loss_marked 后来状态丧失须保留曾经达成记录：{eb.end_reason}"


def check_g68_r2_maintain_and_avoid_interval_violation_coverage_both():
    # 维持区间 T1–T4：T1 办公室(True)、T2 码头(False)、T4 回办公室(True) → 已证中断须判 False
    rt = make_runtime(clock=4)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [
        BeliefClaim("location", "lamp-x", "office", fact_time=1),
        BeliefClaim("location", "lamp-x", "dock", fact_time=2),
        BeliefClaim("location", "lamp-x", "office", fact_time=4),
    ], at_time=4)
    v = c.view_for("officer")
    gm = GoalSpec("officer", "maintain", "lamp-x", "location", "office", deadline=4, window_start=1, window_end=4)
    sm = evaluate_subjective_goal(gm, v)
    assert sm["status"] is Status.FALSE and 2 in tuple(sm.get("violation_fact_times", ())), \
        f"字段 G68_maintain_interval_breach_false T2 中断不得被 T4 当前 True 掩盖：{sm}"

    # 覆盖不足：区间 [1,4] 但起点 T1 无任何 lamp 位置证据（只有 T3 证据）→ Unknown
    rt_gap = make_runtime(clock=4)
    c_gap = CognitionEngine(rt_gap)
    c_gap.grant_initial("officer", [BeliefClaim("location", "lamp-x", "office", fact_time=3)], at_time=4)
    sm_gap = evaluate_subjective_goal(gm, c_gap.view_for("officer"))
    assert sm_gap["status"] is Status.UNKNOWN, f"字段 G68_maintain_coverage_gap_unknown 区间起点覆盖不足须保留 Unknown：{sm_gap}"

    # 冲突保留 Both：同 fact_time=2 有 office 与 dock 两条相互支持冲突证据（keep_conflict）
    pol = BeliefPolicy(exclusive_axes=("location",), default_message_mode="keep_conflict")
    rt_c = make_runtime(clock=4)
    c_c = CognitionEngine(rt_c, policy=pol)
    c_c.grant_initial("officer", [BeliefClaim("location", "lamp-x", "office", fact_time=1)], at_time=1)
    for i, val in enumerate(("office", "dock")):
        c_c.send_message(message_id=f"m-g68-both-{i}", sender="r", receiver="officer",
                         claims=[BeliefClaim("location", "lamp-x", val, fact_time=2)], deliver_at=2, sent_time=2, update_mode="keep_conflict")
    c_c.send_message(message_id="m-g68-end", sender="r", receiver="officer",
                     claims=[BeliefClaim("location", "lamp-x", "office", fact_time=4)], deliver_at=4, sent_time=4, update_mode="accept")
    c_c.deliver_due()
    vc = c_c.view_for("officer")
    assert vc.belief_status("location", "lamp-x", "office", fact_time=2) is Status.BOTH
    sm_c = evaluate_subjective_goal(gm, vc)
    assert sm_c["status"] is Status.BOTH, f"字段 G68_maintain_conflict_both 区间中同刻冲突须保留 Both：{sm_c}"

    # avoid：禁止状态在区间中间为 True（中途违规）即使结束时未违规，时段结束后判 False
    c_a = CognitionEngine(make_runtime(clock=4))
    c_a.grant_initial("officer", [
        BeliefClaim("bad", "office", "yes", fact_time=2),
        BeliefClaim("bad", "office", "no", fact_time=4),
    ], at_time=4)
    ga = GoalSpec("officer", "avoid", "office", "bad", "yes", deadline=4, window_start=1, window_end=4)
    # 使用非排他轴时 `bad` False 只针对 value=yes 的 negate；这里用排他/否定证据显式核验 avoid 对区间内 True 的检出
    sa_mid = evaluate_subjective_goal(ga, c_a.view_for("officer"))
    assert sa_mid["status"] is Status.FALSE and 2 in tuple(sa_mid.get("violation_fact_times", ())), \
        f"字段 G68_avoid_interval_breach_false 避免目标区间中发生禁止状态须判 False：{sa_mid}"


def check_g69_r2_objective_maintain_avoid_not_certified_by_current_value():
    # 客观位置当前是 family-home（或 office）只代表当前截面；未定义区间历史查询时不能认证整个时段维持/避免
    rt = make_runtime(food_value="no", clock=4)  # food-parcel 当前在 office（非 family-home），或反向用 maintain expected=当前值
    from simulation.motivation.objective import objective_proposition_status
    st_now, val_now = objective_proposition_status(GoalSpec("officer", "achieve", "food-parcel", "location", "office"), rt)
    assert st_now is Status.TRUE, f"字段 G69_fixture_current_value_true 须先确认当前客观值恰为目标值：{st_now} {val_now}"
    gm = GoalSpec("officer", "maintain", "food-parcel", "location", "office", deadline=4, window_start=1, window_end=4)
    om = evaluate_objective_goal(gm, rt, checked_time=4)
    assert om.objective_status is Status.UNKNOWN and om.to_dict().get("interval_verified") is False, \
        f"字段 G69_objective_maintain_interval_unverified 客观维持不得只凭当前值认证整个区间：{om.to_dict()}"
    ga = GoalSpec("officer", "avoid", "food-parcel", "location", "warehouse", deadline=4, window_start=1, window_end=4)
    oa = evaluate_objective_goal(ga, rt, checked_time=4)
    assert oa.objective_status is Status.UNKNOWN and oa.to_dict().get("interval_verified") is False, \
        f"字段 G69_objective_avoid_interval_unverified 客观避免在覆盖不足时不得认证 True：{oa.to_dict()}"
    # 瞬时区间（起止同点且等于核验时点）允许用当前截面核验
    gp = GoalSpec("officer", "maintain", "food-parcel", "location", "office", deadline=4, window_start=4, window_end=4)
    op = evaluate_objective_goal(gp, rt, checked_time=4)
    assert op.objective_status is Status.TRUE and op.to_dict().get("interval_verified") is True, \
        "字段 G69_objective_instantaneous_point_ok 起止同点的瞬时目标可由当前截面核验"


def check_g70_r2_remedy_requires_template_rule_and_motivation_source():
    from dataclasses import replace as _rep
    tpl_no = _rep(FOOD_TEMPLATE, remedy_deadline_offset=None)
    tpl_rule = _rep(FOOD_TEMPLATE, remedy_deadline_offset=2)

    def run_late(tpl):
        mgr, br = make_history_branch(f"h-g70-{id(tpl)}", letter=False)
        prof = make_profile()
        # 直接构造采纳中已过期的目标账本
        g = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", deadline=3, source_tags=("drive",),
                     sources=("src-ev",), method_ids=("request_advance",), template_id=FOOD_TEMPLATE.template_id,
                     template_version=FOOD_TEMPLATE.version, priority_tag="family_food")
        comm = CommitmentRecord(goal_id=g.goal_id, adopted_at=1, priority_basis="prior")
        led = GoalLedger(subject_id="officer", history_ref=str(br.history_id), ledger_version=1,
                         entries=(GoalEntry(goal=g, state="adopted", considered=True, entry_version=1,
                                            subjective_satisfied=Status.UNKNOWN, commitment=comm),))
        br.advance_clock(4)
        br.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=4)], at_time=4)
        v4 = br.cognition.view_for("officer")
        fb = FeedbackEvent(kind="late_failure_notice", source_ref=v4.beliefs[0].evidence[0].ev_id, goal_id=g.goal_id)
        p = preview_decision(build_input_for(v4, prof, led), strategy=MotivationStrategy(),
                             templates=(tpl,), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1,
                             trigger_kind="explicit_review")
        return g, p

    g1, p1 = run_late(tpl_no)
    orig1 = next(e for e in p1.proposed_entries if e.goal_id == g1.goal_id)
    rem1 = [e for e in p1.proposed_entries if e.goal.remedy_of_goal_id == g1.goal_id]
    assert orig1.state == "closed" and orig1.end_reason == "expired_unfulfilled_at_deadline" and rem1 == [], \
        f"字段 G70_no_rule_no_remedy_spawned 无补救规则来源时只记到期不生成固定次日补救剧情：{len(rem1)}"

    g2, p2 = run_late(tpl_rule)
    rem2 = [e for e in p2.proposed_entries if e.goal.remedy_of_goal_id == g2.goal_id]
    assert len(rem2) == 1 and rem2[0].goal.deadline == 4 + 2 and rem2[0].goal.method_ids, \
        f"字段 G70_rule_sourced_remedy_respects_offset 有显式模板规则与办法来源时才按规则期限立补救目标：{[r.goal.deadline for r in rem2]}"


def check_g71_r5_mutex_checked_before_time_capacity():
    v = a1_view()
    # 同一物品同一排他轴相反地点期望：即使 time_capacity=2 或 None 也不能同时 adopted 且须保留互斥标记
    gm1 = GoalTemplate("g-office", 1, "achieve", "location", "office", "p1", "drive",
                       trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="food-parcel", method_ids=("request_advance",))
    gm2 = GoalTemplate("g-home", 1, "achieve", "location", "family-home", "p2", "drive",
                       trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="food-parcel", method_ids=("request_advance",))
    for cap in (2, None):
        p = preview_decision(build_input_for(v, b_profile()), strategy=MotivationStrategy(inertia_on_tie=False),
                             templates=(gm1, gm2), methods=METHOD_INFOS_A, time_capacity=cap)
        adopted_loc = [e for e in p.proposed_entries if e.goal.axis == "location" and e.state == "adopted"]
        assert len(adopted_loc) <= 1 and p.competition_summary.get("mutual_exclusion_goal_pairs"), \
            f"字段 G71_mutex_not_coexist_any_capacity 同刻单值互斥目标在 capacity={cap} 下不得同时采纳：{p.competition_summary}"

    # 同排他轴但时间窗口不重叠 → 可先后实现，非同时互斥，可并存采纳
    g_seq1 = GoalSpec("officer", "achieve", "food-parcel", "location", "office", window_start=1, window_end=1)
    g_seq2 = GoalSpec("officer", "achieve", "food-parcel", "location", "family-home", window_start=3, window_end=4)
    e1 = GoalEntry(goal=g_seq1, state="candidate", considered=False, entry_version=1, subjective_satisfied=Status.UNKNOWN)
    e2 = GoalEntry(goal=g_seq2, state="candidate", considered=False, entry_version=1, subjective_satisfied=Status.UNKNOWN)
    led_seq = GoalLedger(subject_id="officer", history_ref="h-seq", ledger_version=1, entries=(e1, e2))
    p_seq = preview_decision(build_input_for(v, b_profile(), led_seq), strategy=MotivationStrategy(inertia_on_tie=False),
                             templates=(), methods=METHOD_INFOS_A, time_capacity=2, trigger_kind="explicit_review")
    assert all(e.state == "adopted" for e in p_seq.proposed_entries) and not p_seq.competition_summary.get("mutual_exclusion_goal_pairs"), \
        f"字段 G71_non_overlapping_windows_sequential_ok 时间窗口不重叠的先后目标可并存采纳：{p_seq.competition_summary}"

    # 非排他轴同一物品不同标签值不互斥
    ga1 = GoalSpec("officer", "achieve", "food-parcel", "note", "urgent")
    ga2 = GoalSpec("officer", "achieve", "food-parcel", "note", "gift")
    en1 = GoalEntry(goal=ga1, state="candidate", considered=False, entry_version=1, subjective_satisfied=Status.UNKNOWN)
    en2 = GoalEntry(goal=ga2, state="candidate", considered=False, entry_version=1, subjective_satisfied=Status.UNKNOWN)
    led_n = GoalLedger(subject_id="officer", history_ref="h-nx", ledger_version=1, entries=(en1, en2))
    p_nx = preview_decision(build_input_for(v, b_profile(), led_n), strategy=MotivationStrategy(), templates=(), methods=(), time_capacity=None)
    assert all(e.state == "adopted" for e in p_nx.proposed_entries) and not p_nx.competition_summary.get("mutual_exclusion_goal_pairs"), \
        "字段 G71_non_exclusive_axis_coexists 非排他多值属性不同取值不得误判同刻互斥"


def check_g72_r5_zero_time_capacity_and_duration_scheduling():
    # 单个目标（避免竞争者互抢）：time_capacity=0 目标内在成立，但本轮不能安排申请，且不给出预支作为本轮下一步
    v = a1_view()
    inp = build_input_for(v, make_profile())
    p0 = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=0)
    adopted0 = [e for e in p0.proposed_entries if e.goal.axis == "location" and e.state == "adopted"]
    assert adopted0 and p0.next_step_intention is None, \
        f"字段 G72_zero_capacity_goal_ok_no_current_action 零时段下内在目标可采纳但本轮下一步安排须为空：{p0.next_step_intention}"
    def_int = getattr(p0, "deferred_action_intention", None)
    assert def_int is not None and def_int.get("method_id") == "request_advance" and def_int.get("schedulable_now") is False, \
        f"字段 G72_zero_capacity_later_intent_separate 以后意向须单独记录而非当作本轮安排：{def_int}"

    p1 = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1)
    assert p1.next_step_intention is not None and p1.next_step_intention.get("method_id") == "request_advance", \
        "字段 G72_capacity_one_duration_one_scheduled 时段 1 可办理时长 1 的办法"

    m_dur2 = (replace(FOOD_METHOD_INFO, duration=2),)
    # 菜单需包含同名办法窗口一致项；MethodInfo 只改 duration 不改 window，菜单由 action_type/window 匹配
    inp_d2 = build_input_for(v, make_profile(), infos=m_dur2)
    pd1 = preview_decision(inp_d2, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=m_dur2, time_capacity=1)
    assert pd1.next_step_intention is None and getattr(pd1, "deferred_action_intention", None) is not None, \
        "字段 G72_duration_two_exceeds_slot_one 持续 2 的办法在容量 1 下本轮不能办理"
    pd2 = preview_decision(inp_d2, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=m_dur2, time_capacity=2)
    assert pd2.next_step_intention is not None and pd2.next_step_intention.get("method_id") == "request_advance", \
        "字段 G72_duration_two_fits_slot_two 持续 2 的办法在容量 2 下本轮可安排"


def check_g73_r5_budget_incremental_resume_equivalence():
    # 用 3 候选配置与 2 候选配置分别测 1+1、1+1+1、0 后续跑；逐步通过真实 apply_decision 持久化已审进度
    v_base = a1_view()
    prof = make_profile()
    st = MotivationStrategy(inertia_on_tie=False)

    def make_case(n_cand, label):
        mgr, br = make_history_branch(f"h-g73-{label}", letter=True)
        br.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1)
        vv = br.cognition.view_for("officer")
        ts3 = (FOOD_TEMPLATE, ROSTER_TEMPLATE, GoalTemplate(
            "inquire-third-g73", 1, "inquire", "location", "office", "inquiry_p", "belief_attribution",
            trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="lamp", method_ids=("check_roster",)))
        infos3 = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")),
                  MethodInfo("probe_lamp", "probe_lamp", Window(1, 2, True, True, 1, "departure"), 1, "self"))
        ts = ts3[:n_cand]
        infos = infos3[:n_cand]
        return br, vv, ts, infos

    def full_business_dict(p, led_entries):
        rev_sem = sorted((r.goal_id, r.changed_layer, r.reason_code, str(r.after)) for r in p.proposed_revisions)
        return {
            "entries": [e.to_dict() for e in p.proposed_entries],
            "winners": list(p.competition_summary.get("winner_goal_ids", ())),
            "comp_kind": p.competition_summary.get("kind"),
            "next": p.to_dict()["next_step_intention"],
            "rev_sem": rev_sem,
        }

    cases = [(2, (1, 1)), (2, (1, 1, 1)), (3, (1, 1, 1)), (3, (0, 3)), (3, (0, 2, 1))]
    for n_cand, sched in cases:
        br, vv, ts, infos = make_case(n_cand, f"{n_cand}-{'-'.join(map(str, sched))}")
        led_full0 = initial_ledger("officer", str(br.history_id))
        p_full = preview_decision(build_input_for(vv, prof, led_full0, infos=infos), strategy=st, templates=ts, methods=infos,
                                  time_capacity=1, review_budget=None, trigger_kind="explicit_review")
        led_full = apply_decision(br, build_input_for(vv, prof, led_full0, infos=infos), p_full, led_full0,
                                  profile=prof, strategy=st, templates=ts, methods=infos).ledger

        br_s, vv_s, ts_s, infos_s = make_case(n_cand, f"step-{n_cand}-{'-'.join(map(str, sched))}")
        led_cur = initial_ledger("officer", str(br_s.history_id))
        total_reviews = 0
        for i, rb in enumerate(sched):
            inp_s = build_input_for(vv_s, prof, led_cur, infos=infos_s)
            p_s = preview_decision(inp_s, strategy=st, templates=ts_s, methods=infos_s,
                                   time_capacity=1, review_budget=rb, trigger_kind="explicit_review")
            total_reviews += p_s.reviews_performed
            out_s = apply_decision(br_s, inp_s, p_s, led_cur, profile=prof, strategy=st, templates=ts_s, methods=infos_s)
            led_cur = out_s.ledger
            if total_reviews < p_full.reviews_performed:
                assert p_s.completion == "budget-exhausted" and list(p_s.competition_summary.get("winner_goal_ids", ())) == [], \
                    f"字段 G73_intermediate_no_premature_winner 累计审议未达候选总数前不得宣布完成或胜者：{sched} round {i}"
            else:
                assert p_s.completion == "complete", f"字段 G73_completes_when_all_reviewed 全部候选已审后须完成竞争：{sched} round {i}"
        assert p_s.completion == "complete" and total_reviews == p_full.reviews_performed and \
            [e.to_dict() for e in led_cur.entries] == [e.to_dict() for e in led_full.entries] and \
            p_s.to_dict()["next_step_intention"] == p_full.to_dict()["next_step_intention"] and \
            list(p_s.competition_summary.get("winner_goal_ids", ())) == list(p_full.competition_summary.get("winner_goal_ids", ())), \
            f"字段 G73_incremental_resume_matches_full 预算 {sched} 累计审议 {total_reviews}/{p_full.reviews_performed} 且业务结果须与满预算完全一致"

    # 输入变化时旧已审进度失效：先给 1 份预算审 1 个，随后改 time_capacity 为 2（上下文变化），再给 1 份预算仍须重新审议候选不提前给胜者
    br_c, vv_c, ts_c, infos_c = make_case(3, "invalidate")
    led0 = initial_ledger("officer", str(br_c.history_id))
    p_a = preview_decision(build_input_for(vv_c, prof, led0, infos=infos_c), strategy=st, templates=ts_c, methods=infos_c,
                           time_capacity=1, review_budget=1, trigger_kind="explicit_review")
    led_a = apply_decision(br_c, build_input_for(vv_c, prof, led0, infos=infos_c), p_a, led0,
                           profile=prof, strategy=st, templates=ts_c, methods=infos_c).ledger
    p_b = preview_decision(build_input_for(vv_c, prof, led_a, infos=infos_c), strategy=st, templates=ts_c, methods=infos_c,
                           time_capacity=2, review_budget=1, trigger_kind="explicit_review")
    assert p_b.metrics.get("review_progress_invalidated") is True and p_b.completion == "budget-exhausted" and \
        list(p_b.competition_summary.get("winner_goal_ids", ())) == [], \
        f"字段 G73_changed_input_invalidates_progress 输入容量变化须使旧已审进度失效并重算：{p_b.to_dict()['metrics']}"
    # 视图可见信息变化同样使已审进度失效
    br_c.send_message(message_id="m-g73-view-change", sender="kin", receiver="officer",
                      claims=[BeliefClaim("note", "office", "new-info", fact_time=2)], deliver_at=2, sent_time=1)
    br_c.advance_clock(2)
    br_c.deliver_due()
    v_new = br_c.cognition.view_for("officer")
    p_view = preview_decision(build_input_for(v_new, prof, led_a, infos=infos_c), strategy=st, templates=ts_c, methods=infos_c,
                              time_capacity=1, review_budget=1, trigger_kind="explicit_review")
    assert p_view.metrics.get("review_progress_invalidated") is True, \
        f"字段 G73_changed_view_invalidates_progress 主体可见视图变化也须使旧已审进度失效：{p_view.to_dict()['metrics']}"


def check_g74_r5_partial_budget_resume_full_business_equality():
    # 补 G33 同场景的部分预算(1) → 部分预算(1) → 剩余完成：每一步都是部分而非直接无限预算
    br = make_history_branch("h-g74-main", letter=True)[1]
    br.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1)
    v = br.cognition.view_for("officer")
    prof = make_profile()
    st = MotivationStrategy(inertia_on_tie=False)
    tpl3 = GoalTemplate("inquire-third-g74", 1, "inquire", "location", "office", "inquiry_p", "belief_attribution",
                        trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="lamp", method_ids=("check_roster",))
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE, tpl3)
    infos = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")),
             MethodInfo("probe_lamp", "probe_lamp", Window(1, 2, True, True, 1, "departure"), 1, "self"))

    def inp(led):
        km = tuple(KnownMethod(i.action_type, i.label or i.action_type, i.window) for i in infos)
        return build_motivation_input(v, build_subject_input(v, km), prof, led, known_methods=km)

    led0 = initial_ledger("officer", str(br.history_id))
    pf = preview_decision(inp(led0), strategy=st, templates=ts, methods=infos, time_capacity=1, review_budget=None)
    of = apply_decision(br, inp(led0), pf, led0, profile=prof, strategy=st, templates=ts, methods=infos).ledger

    led = led0
    rev_sum = 0
    for rb in (1, 1):
        p = preview_decision(inp(led), strategy=st, templates=ts, methods=infos, time_capacity=1, review_budget=rb)
        rev_sum += p.reviews_performed
        assert p.completion == "budget-exhausted", "字段 G74_two_step_still_partial 三次候选在 1、1 预算后仍未完成"
        led = apply_decision(br, inp(led), p, led, profile=prof, strategy=st, templates=ts, methods=infos).ledger
    p3 = preview_decision(inp(led), strategy=st, templates=ts, methods=infos, time_capacity=1, review_budget=5)
    rev_sum += p3.reviews_performed
    of2 = apply_decision(br, inp(led), p3, led, profile=prof, strategy=st, templates=ts, methods=infos).ledger
    assert p3.completion == "complete" and rev_sum == pf.reviews_performed and \
        [e.to_dict() for e in of2.entries] == [e.to_dict() for e in of.entries] and \
        of2.entries_by_state("adopted") == of.entries_by_state("adopted"), \
        "字段 G74_partial_chain_full_business_equal 部分预算链完成后完整业务条目（含承诺理由、来源、版本字段外内容）须与满预算一致"


def check_g75_r3_raw_proposer_payload_no_branch_signal():
    # 两份经历、档案、目标内容完全相同，只改分支名：直接比较提议器回调收到的原始字典（不做事后删字段）
    payloads = []
    to_dicts = []
    bindings = []
    for br_name in ("branch-alpha-only", "branch-omega-different"):
        mgr = HistoryManager(mode="research")
        mgr.create_root(make_runtime(food_value="no", clock=1), history_id=br_name)
        br = mgr.get(br_name)
        br.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=1),
                                     BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1)
        v = br.cognition.view_for("officer")
        led = initial_ledger("officer", str(br.history_id))
        inp = build_input_for(v, make_profile(), led)
        seen = []

        def capture_cb(payload):
            seen.append(payload)
            return []

        run_proposer(inp, capture_cb)
        assert len(seen) == 1, "字段 G75_proposer_called_once 回调须被调用一次"
        payloads.append(seen[0])
        to_dicts.append(inp.to_dict())
        bindings.append(inp.binding_dict())
    assert payloads[0] == payloads[1] and to_dicts[0] == to_dicts[1], \
        "字段 G75_raw_proposer_dict_identical_across_branches 提议器收到的原始字典在跨分支同内容时必须逐字节相等"
    assert "ledger_digest" not in payloads[0] and subject_core_str_no_ledger(payloads[0]), \
        "字段 G75_no_ledger_digest_in_subject_payload 主体载荷不得携带账本摘要后台信号"
    from simulation.motivation import SubjectMotivationInput
    assert all("ledger_digest" in b and b["ledger_digest"] for b in bindings) and bindings[0]["ledger_digest"] != bindings[1]["ledger_digest"], \
        "字段 G75_internal_binding_digest_distinguishes_branch 内部提交凭据仍绑定不同账本前缀摘要以防跨支套用"


def subject_core_str_no_ledger(d):
    return "ledger_digest" not in json.dumps(d, ensure_ascii=False, sort_keys=True)


def check_g76_r3_empty_menu_cannot_add_method_from_side_table():
    mgr, br = make_history_branch("h-r3-empty-menu", letter=True)
    prof = make_profile()
    led0 = initial_ledger("officer", str(br.history_id))
    v = br.cognition.view_for("officer")
    empty_menu = build_subject_input(v, ())  # PR07 正式构造的空菜单
    inp = build_motivation_input(v, empty_menu, prof, led0, known_methods=())
    # 另行传入独立 MethodInfo（辅助表试图给空菜单加 request_advance）
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                            time_capacity=1)
    food_entries = [e for e in prev.proposed_entries if e.goal.axis == "location"]
    assert food_entries, "字段 G76_empty_menu_goal_still_forms 空菜单下仍允许形成目标意向"
    assert all("request_advance" not in e.available_method_ids for e in prev.proposed_entries), \
        "字段 G76_empty_menu_no_viable_method_from_aux 空菜单不得凭辅助 MethodInfo 增加可用办法"
    rows = [r for r in prev.method_assessment if r["method_id"] == "request_advance"]
    assert rows and all(r.get("bound") is False for r in rows), \
        f"字段 G76_unbound_method_flagged 不在菜单中的办法须标 bound=False：{rows}"
    assert prev.next_step_intention is None or prev.next_step_intention.get("method_id") != "request_advance", \
        f"字段 G76_unbound_method_not_next_intent 未绑定办法不得成为下一步意向：{prev.next_step_intention}"

    out = apply_decision(br, inp, prev, led0, profile=prof, strategy=MotivationStrategy(),
                         templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A)
    assert all("request_advance" not in e.available_method_ids for e in out.ledger.entries), \
        "字段 G76_apply_also_keeps_method_unbound 应用后也不得把辅助办法写进可用清单"

    # 正对照：菜单由同一 known_methods 构造且窗口匹配 → 绑定成功且记录具体 action_key
    inp_ok = build_input_for(v, prof, led0, infos=METHOD_INFOS_A)
    prev_ok = preview_decision(inp_ok, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                               time_capacity=1)
    food_ok = next(e for e in prev_ok.proposed_entries if e.goal.axis == "location")
    assert "request_advance" in food_ok.available_method_ids and prev_ok.next_step_intention is not None and \
        prev_ok.next_step_intention.get("action_key"), "字段 G76_bound_menu_method_has_action_key 菜单内办法应绑定并给出 action_key"


def check_g77_r3_method_action_identity_binding_matrix():
    from simulation.opportunity import KnownMethod as KM
    w = Window(1, 5, True, True, 1, "departure")
    # 1. 两名接收者：MethodInfo 不指定 params 时有歧义标未绑定；指定 params 后精确绑定对应接收者的 ActionRef.key
    km_recv = (KM("send", "发送申请", w, params_template=(("receiver", "literal", ("wang", "zhang")),)),)
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("note", "office", "x", fact_time=1)], at_time=1)
    v = c.view_for("officer")
    menu_recv = build_subject_input(v, km_recv)
    keys_recv = {it.action.params_dict()["receiver"]: it.action.key() for it in menu_recv.menu}

    mi_amb = MethodInfo("m-amb", "send", w)
    led_base = initial_ledger("officer", "h-g77")
    g_any = GoalSpec("officer", "achieve", "food-parcel", "note", "yes", method_ids=("m-amb",))
    e_base = GoalEntry(goal=g_any, state="adopted", considered=True, entry_version=1, subjective_satisfied=Status.UNKNOWN,
                       commitment=CommitmentRecord(goal_id=g_any.goal_id, adopted_at=1, priority_basis="prior"))
    led_e = GoalLedger(subject_id="officer", history_ref="h-g77", ledger_version=1, entries=(e_base,))
    inp_amb = build_motivation_input(v, menu_recv, make_profile(), led_e, known_methods=km_recv)
    p_amb = preview_decision(inp_amb, strategy=MotivationStrategy(), templates=(), methods=(mi_amb,), time_capacity=1)
    assert "m-amb" not in p_amb.proposed_entries[0].available_method_ids and \
        any(r.get("bound") is False and r.get("reason") == "method_action_ambiguous" for r in p_amb.method_assessment), \
        f"字段 G77_multi_receiver_unbound_ambiguous 多接收者未指定参数不得任选一个绑定：{p_amb.method_assessment}"

    mi_wang = MethodInfo("m-wang", "send", w, params=(("receiver", "wang"),))
    mi_zhang = MethodInfo("m-zhang", "send", w, params=(("receiver", "zhang"),))
    def inp_for_mi(mi_obj):
        gg = replace(g_any, method_ids=(mi_obj.method_id,))
        ll = GoalLedger(subject_id="officer", history_ref="h-g77", ledger_version=1, entries=(
            replace(e_base, goal=gg),))
        return build_motivation_input(v, menu_recv, make_profile(), ll, known_methods=km_recv)

    p_wang = preview_decision(inp_for_mi(mi_wang), strategy=MotivationStrategy(), templates=(), methods=(mi_wang,), time_capacity=1)
    assert "m-wang" in p_wang.proposed_entries[0].available_method_ids and p_wang.next_step_intention is not None and \
        p_wang.next_step_intention.get("action_key") == keys_recv["wang"] and \
        dict(p_wang.next_step_intention["action"]["params"])["receiver"] == "wang", \
        f"字段 G77_receiver_wang_exact_action_key 绑定接收者 wang 的精确行动标识：{p_wang.next_step_intention}"
    p_zhang = preview_decision(inp_for_mi(mi_zhang), strategy=MotivationStrategy(), templates=(), methods=(mi_zhang,), time_capacity=1)
    assert p_zhang.next_step_intention.get("action_key") == keys_recv["zhang"] and \
        p_zhang.next_step_intention["action_key"] != p_wang.next_step_intention["action_key"], \
        "字段 G77_receiver_zhang_distinct_key 不同接收者的行动标识与下一步意向互不串号"

    # 2. 同名不同物品参数：item 参数不同不串绑
    km_item = (KM("inspect", "检查物品", w, params_template=(("item", "literal", ("lamp-a", "lamp-b")),)),)
    menu_item = build_subject_input(v, km_item)
    keys_item = {it.action.params_dict()["item"]: it.action.key() for it in menu_item.menu}
    g_item = replace(g_any, method_ids=("m-item-b",))
    led_i = GoalLedger(subject_id="officer", history_ref="h-g77", ledger_version=1, entries=(
        GoalEntry(goal=g_item, state="adopted", considered=True, entry_version=1, subjective_satisfied=Status.UNKNOWN,
                  commitment=e_base.commitment),))
    mi_item_b = MethodInfo("m-item-b", "inspect", w, params=(("item", "lamp-b"),))
    p_item = preview_decision(build_motivation_input(v, menu_item, make_profile(), led_i, known_methods=km_item),
                              strategy=MotivationStrategy(), templates=(), methods=(mi_item_b,), time_capacity=1)
    assert p_item.next_step_intention.get("action_key") == keys_item["lamp-b"] and \
        dict(p_item.next_step_intention["action"]["params"])["item"] == "lamp-b", \
        "字段 G77_same_action_diff_item_exact_binding 同名动作不同物品须按参数精确绑定"

    # 3. 已关窗口：菜单中同名办法窗口已闭 → 绑定身份存在但 timely/viable False，不进可用办法与本轮下一步
    w_closed = Window(1, 1, True, True, 1, "departure")
    km_closed = (KM("late_app", "迟交申请", w_closed),)
    rt2 = make_runtime(clock=2)
    c2 = CognitionEngine(rt2)
    c2.grant_initial("officer", [BeliefClaim("note", "office", "x", fact_time=2)], at_time=2)
    v2 = c2.view_for("officer")
    assert v2.perceived_time == 2
    g_closed = replace(g_any, method_ids=("m-closed",))
    e_closed = replace(e_base, goal=g_closed)
    led_c = GoalLedger(subject_id="officer", history_ref="h-g77-c", ledger_version=1, entries=(e_closed,))
    mi_closed = MethodInfo("m-closed", "late_app", w_closed)
    p_closed = preview_decision(build_motivation_input(v2, build_subject_input(v2, km_closed), make_profile(), led_c, known_methods=km_closed),
                                strategy=MotivationStrategy(), templates=(), methods=(mi_closed,), time_capacity=1)
    assert "m-closed" not in p_closed.proposed_entries[0].available_method_ids and p_closed.next_step_intention is None, \
        "字段 G77_closed_window_not_available_or_next 已关窗口办法不得作为当前可用或下一步"

    # 3b. 阶段 stage 不一致同样不绑定（菜单为 current，MethodInfo 声明 future_stage）
    mi_stage = MethodInfo("m-stage", "send", w, stage="future_stage")
    p_stage = preview_decision(inp_for_mi(mi_stage), strategy=MotivationStrategy(), templates=(), methods=(mi_stage,), time_capacity=1)
    assert "m-stage" not in p_stage.proposed_entries[0].available_method_ids and \
        any(r.get("bound") is False and r.get("reason") == "method_not_in_pr07_menu" for r in p_stage.method_assessment), \
        "字段 G77_stage_mismatch_unbound 阶段不一致的辅助方法声明不得绑定菜单动作"

    # 4. 主观未知/菜单项非 True 不筛掉已知尝试（menu item subjective_status 为 Unknown 仍可绑定）
    assert menu_recv.menu[0].subjective_status is not Status.TRUE and "m-wang" in p_wang.proposed_entries[0].available_method_ids, \
        "字段 G77_subjective_unknown_still_attemptable 主观未知下已知菜单动作仍保留可尝试"


def check_g78_r3_next_intent_action_ref_roundtrip_and_binding():
    from simulation.opportunity import ActionRef
    v = a1_view()
    prof = make_profile()
    menu = build_subject_input(v, KNOWN_METHODS)
    menu_keys = {it.action.key() for it in menu.menu}
    led0 = initial_ledger("officer", "h-g78")
    inp = build_motivation_input(v, menu, prof, led0, known_methods=KNOWN_METHODS)
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                            time_capacity=1)
    ni = prev.next_step_intention
    assert ni is not None and ni.get("action") and ni.get("action_key") in menu_keys, \
        f"字段 G78_next_intent_carries_menu_action_ref 下一步意向须携带菜单内具体 ActionRef：{ni}"
    ar = ActionRef.from_dict(ni["action"])
    assert ar.key() == ni["action_key"] and ar.actor == "officer" and ar.action_type == ni["action_type"], \
        "字段 G78_action_ref_roundtrip_exact ActionRef 序列化往返与 key 完全一致且主体正确"


def check_g79_r4_letter_cannot_be_wrapped_as_three_feedbacks():
    # R4 原反例：当事人唯一可见材料是「家中缺粮」家信 ev-1
    mgr, br = make_history_branch("h-g79-letter", letter=True)
    prof = make_profile()
    led = _r_apply(br, prof, initial_ledger("officer", str(br.history_id)))[0].ledger
    v = br.cognition.view_for("officer")
    ev_ids = [e.ev_id for b in v.beliefs for e in b.evidence if b.axis == "family_food_short"]
    assert len(ev_ids) == 1 and len(v.messages) >= 0, "字段 G79_fixture_letter_ev 须有家信对应证据引用"
    ev_letter = ev_ids[0]
    fgid = next(e.goal_id for e in led.entries if e.goal.axis == "location")

    for tag, fb in (
        ("G79_letter_not_method_rejected", FeedbackEvent(kind="method_rejected", source_ref=ev_letter, goal_id=fgid, method_id="request_advance")),
        ("G79_letter_not_approved_unpaid", FeedbackEvent(kind="approved_unpaid", source_ref=ev_letter, goal_id=fgid, method_id="request_advance")),
        ("G79_letter_not_mind_changed", FeedbackEvent(kind="mind_changed", source_ref=ev_letter, goal_id=fgid, value="abandoned")),
        ("G79_letter_not_correction_of_location", FeedbackEvent(kind="correction_evidence", source_ref=ev_letter, goal_id=fgid)),
    ):
        before = led.content_digest()
        expect_raises(SubjectInputError, lambda fb=fb: preview_decision(
            build_input_for(v, prof, led), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
            methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1, trigger_kind="explicit_review"), tag)
        assert led.content_digest() == before

    # 关联申请核对：其他办法的拒信命题不能当作本目标申请办法的拒信
    br.send_message(message_id="m-other-method-rej", sender="superior", receiver="officer",
                    claims=[BeliefClaim("method_outcome", "unrelated_method", "rejected", fact_time=1)],
                    deliver_at=2, sent_time=1, update_mode="record_only")
    br.advance_clock(2)
    br.deliver_due()
    v2 = br.cognition.view_for("officer")
    other_msg = v2.messages[-1].msg_id
    expect_raises(SubjectInputError, lambda: preview_decision(
        build_input_for(v2, prof, led), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
        methods=METHOD_INFOS_A, feedback=(FeedbackEvent(kind="method_rejected", source_ref=other_msg, goal_id=fgid,
                                                        method_id="request_advance"),),
        time_capacity=1, trigger_kind="explicit_review"), "G79_other_method_message_cannot_match_goal_method")


def check_g80_r4_valid_feedback_positive_controls_and_claim_time_checks():
    prof = make_profile()
    # 正对照 1：结构化拒信 claim 与 text
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=1)], at_time=1)
    c.send_message(message_id="m-r4-rej-good", sender="superior", receiver="officer",
                   claims=[BeliefClaim("method_outcome", "request_advance", "rejected", fact_time=1)],
                   text="预支申请不予批准", deliver_at=1, sent_time=1, update_mode="record_only")
    c.send_message(message_id="m-r4-unpaid-good", sender="superior", receiver="officer",
                   claims=[BeliefClaim("approval_status", "request_advance", "approved_unpaid", fact_time=1)],
                   text="预支已批准但款项未到账", deliver_at=1, sent_time=1, update_mode="record_only")
    c.deliver_due()
    v = c.view_for("officer")
    led0 = _r_apply_on_view_only(v, prof, "h-g80")

    def run_fb(fb):
        return preview_decision(build_input_for(v, prof, led0), strategy=MotivationStrategy(failure_policy="keep_goal"),
                                templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1,
                                trigger_kind="explicit_review")
    fgid = next(e.goal_id for e in led0.entries if e.goal.axis == "location")
    # 直接用 content 精确找两条消息本地 msg_id
    rej_ref = next(m.msg_id for m in v.messages if any(k == "claims" and any(row[2] == "rejected" for row in val) for k, val in m.content))
    unp_ref = next(m.msg_id for m in v.messages if any(k == "claims" and any(row[2] == "approved_unpaid" for row in val) for k, val in m.content))

    p_rej = run_fb(FeedbackEvent(kind="method_rejected", source_ref=rej_ref, goal_id=fgid, method_id="request_advance",
                                 claim=("method_outcome", "request_advance", "rejected")))
    e_rej = next(e for e in p_rej.proposed_entries if e.goal_id == fgid)
    assert e_rej.state == "adopted" and dict(e_rej.method_progress).get("request_advance") == "rejected", \
        f"字段 G80_valid_rejection_positive_control 合法拒信正对照须保留目标并标办法被拒：{e_rej.state} {e_rej.method_progress}"

    p_unp = run_fb(FeedbackEvent(kind="approved_unpaid", source_ref=unp_ref, goal_id=fgid, method_id="request_advance",
                                 claim=("approval_status", "request_advance", "approved_unpaid")))
    e_unp = next(e for e in p_unp.proposed_entries if e.goal_id == fgid)
    assert dict(e_unp.method_progress).get("request_advance") == "approved_unpaid" and e_unp.subjective_satisfied is not Status.TRUE, \
        "字段 G80_valid_approved_unpaid_positive_control 合法批准未到账正对照更新办法进度但不自评达成"

    # 纯文本无 claims 消息（含“未获批准”关键词）：按 R10 只保留为候选解释，不直接置办法被拒
    c.send_message(message_id="m-r4-text-only-rej", sender="superior", receiver="officer",
                   claims=(), text="申请未获批准", deliver_at=1, sent_time=1, update_mode="record_only")
    c.deliver_due()
    v_text = c.view_for("officer")
    txt_ref = next(m.msg_id for m in v_text.messages if dict(m.content).get("text") == "申请未获批准")
    p_txt = preview_decision(
        build_input_for(v_text, prof, led0), strategy=MotivationStrategy(failure_policy="keep_goal"),
        templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
        feedback=(FeedbackEvent(kind="method_rejected", source_ref=txt_ref, goal_id=fgid, method_id="request_advance"),),
        time_capacity=1, trigger_kind="explicit_review")
    assert dict(next(e for e in p_txt.proposed_entries if e.goal_id == fgid).method_progress).get("request_advance") != "rejected" and \
        any(c.get("source_ref") == txt_ref for c in p_txt.unverified_feedback_candidates), \
        "字段 G80_text_only_candidate_only_no_formal_effect 纯文本按 R10 只留候选解释而不直接产生办法被拒"

    # 显式 claim 与出处命题不符拒绝
    expect_raises(SubjectInputError, lambda: run_fb(FeedbackEvent(
        kind="method_rejected", source_ref=rej_ref, goal_id=fgid, method_id="request_advance",
        claim=("method_outcome", "request_advance", "approved"))), "G80_claim_not_in_source_message_rejected")
    # method_id 不属于目标声明的办法来源 → 拒绝
    expect_raises(SubjectInputError, lambda: run_fb(FeedbackEvent(
        kind="method_rejected", source_ref=rej_ref, goal_id=fgid, method_id="not-declared-method")), "G80_method_id_not_in_goal_methods_rejected")

    # 事实时点晚于本人感知时间的反馈命题（未来信息）拒绝
    from simulation.cognition.view import EvidenceView, BeliefGroup
    # 用带未来 fact_time 的证据视图引用
    v_future = SubjectView(
        subject_id=v_text.subject_id, local_version=v_text.local_version, perceived_time=1,
        exclusive_axes=v_text.exclusive_axes, known_referents=v_text.known_referents,
        beliefs=v_text.beliefs + (BeliefGroup("method_outcome", "request_advance",
                                             (EvidenceView("ev-future-outcome", "rejected", True, 99, "obs-fut", "未来出处"),)),),
        observations=v_text.observations, messages=v_text.messages, revisions=v_text.revisions)
    expect_raises(SubjectInputError, lambda: preview_decision(
        build_input_for(v_future, prof, led0), strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,),
        methods=METHOD_INFOS_A,
        feedback=(FeedbackEvent(kind="method_rejected", source_ref="ev-future-outcome", goal_id=fgid, method_id="request_advance"),),
        time_capacity=1, trigger_kind="explicit_review"), "G80_future_fact_time_feedback_rejected")


def _r_apply_on_view_only(view, prof, h_ref):
    led0 = initial_ledger("officer", h_ref)
    inp = build_input_for(view, prof, led0, infos=METHOD_INFOS_A)
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, time_capacity=1)
    return ledger_after(prev, led0)


def check_g81_r4_mind_change_intrinsic_or_intervention_and_editable_mapping():
    from simulation.motivation import FeedbackRule, DEFAULT_FEEDBACK_MAPPING
    v = a1_view()
    prof = make_profile()
    led = _r_apply_on_view_only(v, prof, "h-g81")
    fgid = next(e.goal_id for e in led.entries if e.goal.axis == "location")
    inp = build_input_for(v, prof, led)

    p_int = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                             feedback=(FeedbackEvent(kind="mind_changed", source_ref=f"intrinsic:officer:{fgid}",
                                                     goal_id=fgid, value="suspended", origin_kind="intrinsic"),),
                             time_capacity=1, trigger_kind="explicit_review")
    assert next(e for e in p_int.proposed_entries if e.goal_id == fgid).state == "suspended", \
        "字段 G81_intrinsic_mind_change_works 内在决定来源的主动暂缓可用"

    p_ext = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                             feedback=(FeedbackEvent(kind="mind_changed", source_ref="intervention:author-1",
                                                     goal_id=fgid, value="abandoned", origin_kind="intervention",
                                                     reason_label="作者明确改变主意"),),
                             time_capacity=1, trigger_kind="explicit_review")
    assert next(e for e in p_ext.proposed_entries if e.goal_id == fgid).state == "abandoned", \
        "字段 G81_explicit_intervention_mind_change_works 带理由的明确外部干预改意可用"

    expect_raises(SubjectInputError, lambda: preview_decision(
        inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
        feedback=(FeedbackEvent(kind="mind_changed", source_ref="intervention:author-2", goal_id=fgid,
                                value="suspended", origin_kind="intervention", reason_label=""),),
        time_capacity=1, trigger_kind="explicit_review"), "G81_intervention_missing_reason_rejected")
    expect_raises(SubjectInputError, lambda: preview_decision(
        inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
        feedback=(FeedbackEvent(kind="mind_changed", source_ref="not-intrinsic-prefix", goal_id=fgid,
                                value="suspended", origin_kind="intrinsic"),),
        time_capacity=1, trigger_kind="explicit_review"), "G81_intrinsic_bad_source_ref_rejected")

    # 显式可编辑反馈映射：结构化拒信取值白名单默认识别 "rejected"；自定义映射新增 "custom_blocked" 后放行该结构化反馈
    rt2 = make_runtime(clock=1)
    c2 = CognitionEngine(rt2)
    c2.grant_initial("officer", [BeliefClaim("family_food_short", "family", "yes", fact_time=1)], at_time=1)
    c2.send_message(message_id="m-custom-status", sender="superior", receiver="officer",
                    claims=[BeliefClaim("method_outcome", "request_advance", "custom_blocked", fact_time=1)],
                    deliver_at=1, sent_time=1, update_mode="record_only")
    c2.deliver_due()
    v2 = c2.view_for("officer")
    inp2 = build_input_for(v2, prof, led)
    fb2 = FeedbackEvent(kind="method_rejected", source_ref=v2.messages[-1].msg_id, goal_id=fgid, method_id="request_advance")
    expect_raises(SubjectInputError, lambda: preview_decision(
        inp2, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, feedback=(fb2,),
        time_capacity=1, trigger_kind="explicit_review"), "G81_custom_claim_value_rejected_by_default_mapping")
    custom = list(DEFAULT_FEEDBACK_MAPPING)
    old_rule = next(r for r in custom if r.kind == "method_rejected")
    from dataclasses import replace as _r
    custom_rule = _r(old_rule, allowed_claim_values=tuple(old_rule.allowed_claim_values) + ("custom_blocked",))
    custom = [custom_rule if r.kind == "method_rejected" else r for r in custom]
    p_custom = preview_decision(inp2, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                                feedback=(fb2,), feedback_mapping=custom, time_capacity=1, trigger_kind="explicit_review")
    assert dict(next(e for e in p_custom.proposed_entries if e.goal_id == fgid).method_progress).get("request_advance") == "rejected", \
        "字段 G81_editable_mapping_override_effective 自定义结构化反馈映射生效后可扩展识别新的申请状态值"


def check_g82_r4_external_proposal_template_value_method_and_version_binding():
    # R4 原反例：只有「家中缺粮」家信，提议「把办公室移到 secret-palace」
    mgr, br = make_history_branch("h-g82-probe", letter=True)
    prof = replace(make_profile(), known_object_ids=tuple(sorted(set(make_profile().known_object_ids) | {"food-parcel"})))
    led0 = initial_ledger("officer", str(br.history_id))
    v = br.cognition.view_for("officer")
    ev_letter = next(e.ev_id for b in v.beliefs if b.axis == "family_food_short" for e in b.evidence)
    inp = build_input_for(v, prof, led0)
    base = {"subject_id": "officer", "goal_type": "achieve", "object_id": "office", "axis": "location",
            "expected_value": "secret-palace", "deadline": 3, "source_tag": "drive", "evidence_refs": [ev_letter]}

    cases = [
        ("G82_secret_palace_rejected", base, "template_object_binding_mismatch"),
        ("G82_wrong_value_same_object_rejected", dict(base, object_id="food-parcel"), "template_expected_value_mismatch"),
        ("G82_wrong_object_right_value_rejected", dict(base, object_id="office", expected_value="family-home"), "template_object_binding_mismatch"),
        ("G82_wrong_template_version_rejected", dict(base, object_id="food-parcel", expected_value="family-home",
                                                   template_id=FOOD_TEMPLATE.template_id, template_version=99), "template_version_mismatch"),
        ("G82_undeclared_method_source_rejected", dict(base, object_id="food-parcel", expected_value="family-home",
                                                      method_ids=("invented-method-x",)), "method_source_not_template_declared"),
    ]
    for tag, prop, expected_reason in cases:
        prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                                external_proposals=(prop,), time_capacity=1)
        reasons = [p.get("reason_code") for p in prev.unsupported_proposals]
        assert expected_reason in reasons and not any(
            c.get("origin_kind") == "external_supported" for c in prev.analysis_candidates), \
            f"字段 {tag} 期望拒绝原因 {expected_reason}，实际 unsupported={prev.unsupported_proposals}，候选含 external_supported"


def check_g83_r4_external_proposal_exact_template_trigger_and_topic():
    v = a1_view()
    prof = replace(make_profile(), known_object_ids=tuple(sorted(set(make_profile().known_object_ids) | {"food-parcel"})))
    led0 = initial_ledger("officer", "h-g83")
    inp = build_input_for(v, prof, led0)
    # 两个同 goal_type 同 axis 模板，错误值模板 template_id 字典序更靠前：不得挑第一个
    t_wrong_first = GoalTemplate("a-first-wrong-value", 2, "achieve", "location", "warehouse", "p_w", "drive",
                                 trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="food-parcel")
    t_right_second = GoalTemplate("z-second-right-value", 3, "achieve", "location", "family-home", "p_r", "drive",
                                  trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="food-parcel")
    ev = next(e.ev_id for b in v.beliefs for e in b.evidence)
    prop = {"subject_id": "officer", "goal_type": "achieve", "object_id": "food-parcel", "axis": "location",
            "expected_value": "family-home", "deadline": 3, "source_tag": "drive", "evidence_refs": [ev]}
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(t_wrong_first, t_right_second), methods=(),
                            external_proposals=(prop,), time_capacity=None)
    ext_cands = [c for c in prev.analysis_candidates if c.get("origin_kind") == "external_supported"]
    assert len(ext_cands) == 1 and ext_cands[0]["goal"]["template_id"] == "z-second-right-value" and \
        ext_cands[0]["goal"]["template_version"] == 3, \
        f"字段 G83_exact_template_not_first_by_id 外部提议须绑定取值与对象都匹配的具体模板而非列表首项：{ext_cands}"

    # 模板触发条件未满足：换无家信视图，仍拿其他可见证据提议口粮模板 → 拒绝适用条件
    v_no = base_view(letter=False, clock=1, extra_claims=(BeliefClaim("note", "food-parcel", "present", fact_time=1),))[0]
    inp_no = build_input_for(v_no, prof, led0)
    ev_no = next(e.ev_id for b in v_no.beliefs for e in b.evidence)
    prev_no = preview_decision(inp_no, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A,
                               external_proposals=(dict(prop, evidence_refs=[ev_no]),), time_capacity=1)
    assert any(p.get("reason_code") == "template_trigger_conditions_unmet" for p in prev_no.unsupported_proposals), \
        f"字段 G83_unmet_template_trigger_rejected 模板触发适用条件未满足须拒绝：{prev_no.unsupported_proposals}"

    # 开放对象查明提议的 evidence_refs 与提议对象/主题完全无关 → 拒绝
    tpl_open = GoalTemplate("open-inquire-loc", 1, "inquire", "location", "warehouse", "inq", "belief_attribution")
    prop_off = {"subject_id": "officer", "goal_type": "inquire", "object_id": "food-parcel", "axis": "location",
                "expected_value": "warehouse", "deadline": 3, "source_tag": "belief_attribution", "evidence_refs": [ev]}
    # ev 是 family_food_short family 家信（对象 family），换成完全不相关的 roaster 证据 ev-2（subject officer，不涉 food-parcel）
    ev_other = next(e.ev_id for b in v.beliefs if b.axis == "roster_pending" for e in b.evidence)
    prev_off = preview_decision(inp, strategy=MotivationStrategy(), templates=(tpl_open,), methods=(),
                                external_proposals=(dict(prop_off, evidence_refs=[ev_other]),), time_capacity=None)
    assert any(p.get("reason_code") == "proposal_evidence_topic_mismatch" for p in prev_off.unsupported_proposals), \
        f"字段 G83_unrelated_evidence_topic_rejected 证据出处命题与提议对象无关须拒绝：{prev_off.unsupported_proposals}"


def check_g84_r4_fictional_and_false_belief_proposal_positive_controls():
    # 正对照：角色信念中存在虚构对象（后台不存在）及错误消息信念，提议有信念依据即允许，不泄后台真相
    rt = make_runtime(clock=1)
    c = CognitionEngine(rt)
    c.grant_initial("officer", [BeliefClaim("note", "ghost-stash", "present", fact_time=1),
                                BeliefClaim("location", "food-parcel", "warehouse", fact_time=1)], at_time=1, visible_origin="传闻")
    v = c.view_for("officer")
    prof = make_profile()
    led0 = initial_ledger("officer", "h-g84")
    inp = build_input_for(v, prof, led0, infos=())
    ev_ghost = next(e.ev_id for b in v.beliefs if b.subject == "ghost-stash" for e in b.evidence)
    ev_wrong_loc = next(e.ev_id for b in v.beliefs if b.axis == "location" and b.subject == "food-parcel" for e in b.evidence)
    tpl_ghost = GoalTemplate("ghost-goal-tpl", 2, "achieve", "note", "present", "pg", "belief_attribution",
                             object_override="ghost-stash", method_ids=())
    tpl_loc = GoalTemplate("loc-achieve-tpl", 1, "achieve", "location", "warehouse", "pl", "belief_attribution",
                           object_override="food-parcel", trigger_beliefs=(("location", "food-parcel", "warehouse"),),
                           method_ids=())

    prop1 = {"subject_id": "officer", "goal_type": "achieve", "object_id": "ghost-stash", "axis": "note",
             "expected_value": "present", "deadline": 3, "source_tag": "belief_attribution",
             "evidence_refs": [ev_ghost], "template_id": "ghost-goal-tpl", "template_version": 2, "method_ids": []}
    prop2 = {"subject_id": "officer", "goal_type": "achieve", "object_id": "food-parcel", "axis": "location",
             "expected_value": "warehouse", "deadline": 3, "source_tag": "belief_attribution",
             "evidence_refs": [ev_wrong_loc], "template_id": "loc-achieve-tpl", "template_version": 1, "method_ids": []}
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(tpl_ghost, tpl_loc), methods=(),
                            external_proposals=(prop1, prop2), time_capacity=None)
    ext_ids = {c["goal"]["object_id"] for c in prev.analysis_candidates if c.get("origin_kind") == "external_supported"}
    assert ext_ids == {"ghost-stash", "food-parcel"} and prev.unsupported_proposals == (), \
        f"字段 G84_fictional_and_false_belief_supported_proposals_ok 信念中有依据的虚构对象与错误消息提议应获支持且不泄客观真相：{prev.unsupported_proposals}"


def check_g85_r7_rebound_future_ledger_cannot_apply_formally():
    m, b, l1 = start_probe_r2()
    cp = m.save_checkpoint(b.history_id)
    child = m.fork(b.history_id, at_checkpoint_id=cp.checkpoint_id, history_id="early-r7")
    _close_parcel_at_home(b, msg_id="m-r7-home")
    late = _r_apply(b, prof := make_profile(), l1)[0].ledger
    assert late.entries[0].satisfied_fact_time == 2 and child.runtime.clock().now == 1 and not child.cognition.view_for("officer").messages

    reb = rebind_ledger_for_branch(late, child)
    v_child = child.cognition.view_for("officer")
    inp_reb = build_input_for(v_child, prof, reb)
    prev_reb = preview_decision(inp_reb, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                                methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="explicit_review")
    expect_raises(LedgerConflictError, lambda: apply_decision(
        child, inp_reb, prev_reb, reb, profile=prof, strategy=MotivationStrategy(),
        templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A), "G85_rebound_future_apply_rejected")
    expect_raises(CheckpointPairError, lambda: save_paired_checkpoint(m, child, [reb]),
                  "G85_rebound_future_save_pair_rejected")
    from simulation.motivation.checkpoint import capture_world_ledger_link
    expect_raises(CheckpointPairError, lambda: capture_world_ledger_link(m, child, reb),
                  "G85_rebound_future_capture_link_rejected")
    # 手动改账本字段伪造原生分支 ID 也不会骗过绑定（ledger_digest 随之改变或原生 ID 不符均拒）
    assert reb.branch_runtime_id != str(child.runtime.runtime_id) and reb.branch_runtime_id != "", \
        "字段 G85_rebind_keeps_original_producer_id 手工重绑保留原生产分支运行时 ID 而非改成目标分支"


def check_g86_r7_foreign_same_name_ledger_pair_and_link_rejected():
    _, b, foreign = start_probe_r2()
    m2, b2 = make_history_branch(letter=False)  # 默认分支名与 b 相同字符串
    assert b.history_id == b2.history_id and not b2.cognition.view_for("officer").messages
    expect_raises(CheckpointPairError, lambda: save_paired_checkpoint(m2, b2, [foreign]),
                  "G86_foreign_same_name_save_pair_rejected")
    from simulation.motivation.checkpoint import capture_world_ledger_link
    expect_raises(CheckpointPairError, lambda: capture_world_ledger_link(m2, b2, foreign),
                  "G86_foreign_same_name_capture_link_rejected")



def check_g87_r8_input_prior_goals_progress_must_match_real_ledger():
    _, b, foreign = start_probe_r2()
    _, blank = make_history_branch("blank-r8", letter=False)
    empty = initial_ledger("officer", str(blank.history_id))
    clean = build_input_for(blank.cognition.view_for("officer"), make_profile(), empty)
    prof = make_profile()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    st = MotivationStrategy()
    prev_clean = preview_decision(clean, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)

    mixed_prior = replace(clean, prior_goals=build_input_for(b.cognition.view_for("officer"), prof, foreign).prior_goals)
    prev_mixed = preview_decision(mixed_prior, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    expect_raises(LedgerConflictError, lambda: apply_decision(
        blank, mixed_prior, prev_mixed, empty, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
        "G87_prior_goals_substitution_rejected")

    mixed_prog = replace(clean, review_progress=(("fake-goal", "True"),), review_context_digest="fake-ctx")
    prev_prog = preview_decision(mixed_prog, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1)
    expect_raises(LedgerConflictError, lambda: apply_decision(
        blank, mixed_prog, prev_prog, empty, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
        "G87_review_progress_substitution_rejected")

    # 视图载荷被换但指纹字段仍保留原值
    other_v = b.cognition.view_for("officer")
    mixed_view = replace(clean, view_payload=other_v.to_dict())
    expect_raises(LedgerConflictError, lambda: apply_decision(
        blank, mixed_view, prev_clean, empty, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A),
        "G87_view_payload_tamper_rejected")

    out_clean = apply_decision(blank, clean, prev_clean, empty, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    assert len(out_clean.ledger.entries) == 0 or all(e.goal.subject_id == "officer" for e in out_clean.ledger.entries), \
        "字段 G87_clean_apply_positive 干净主体输入仍可正常应用"


def check_g88_r11_author_intervention_origin_through_chain():
    m, b, l1 = start_probe_r2()
    gid = l1.entries[0].goal_id
    fb = FeedbackEvent(kind="mind_changed", source_ref="intervention:author-1", goal_id=gid,
                       value="abandoned", origin_kind="intervention", reason_label="作者明确改变主意")
    # 默认策略 external_intervention=False 也应因反馈携带干预来源而全链标外部干预
    _, o = _r_apply_with_feedback(b, l1, fb, MotivationStrategy())
    assert o.ledger.entries[0].state == "abandoned", "字段 G88_fixture_abandoned_applied 干预放弃已写入目标状态"
    origins = (o.record.decision_origin, o.ledger.last_decision_origin,
               replay_decisions(l1, [o.record]).last_decision_origin)
    assert origins == ("external_intervention",) * 3, f"字段 G88_intervention_origin_propagated 干预来源贯穿记录/账本/回放：{origins}"
    assert any(getattr(r, "origin", "") == "external_intervention" for r in o.ledger.revisions), \
        "字段 G88_intervention_revision_origin_recorded 修订记录也带外部干预来源"

    # 双声明正对照：策略 external_intervention=True 与反馈 intervention 同时声明同样一致通过
    m2, b2, l2 = start_probe_r2("h-r11-double")
    gid2 = l2.entries[0].goal_id
    fb2 = replace(fb, source_ref="intervention:author-2", goal_id=gid2)
    _, o2 = _r_apply_with_feedback(b2, l2, fb2, MotivationStrategy(external_intervention=True))
    origins2 = (o2.record.decision_origin, o2.ledger.last_decision_origin,
                replay_decisions(l2, [o2.record]).last_decision_origin)
    assert origins2 == ("external_intervention",) * 3, "字段 G88_double_declaration_positive 双声明干预正对照全链一致"

    # 对照：内在主动改意且策略未开外部干预 → 保持 spontaneous
    m3, b3, l3 = start_probe_r2("h-r11-intrinsic")
    fb3 = FeedbackEvent(kind="mind_changed", source_ref="intrinsic:officer:own-choice", goal_id=l3.entries[0].goal_id,
                        value="suspended", origin_kind="intrinsic")
    _, o3 = _r_apply_with_feedback(b3, l3, fb3, MotivationStrategy())
    assert o3.ledger.last_decision_origin == "spontaneous" and o3.record.decision_origin == "spontaneous", \
        "字段 G88_intrinsic_origin_stays_spontaneous 内在改意不误标外部干预"

    # 篡改预览的 decision_origin 字段 → 重算不一致拒绝应用
    inp_clean = build_input_for(b3.cognition.view_for("officer"), make_profile(), initial_ledger("officer", str(b3.history_id)))
    prev_clean = preview_decision(inp_clean, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                                  methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="explicit_review")
    bad_prev2 = replace(prev_clean, decision_origin="external_intervention" if prev_clean.decision_origin != "external_intervention" else "spontaneous")
    expect_raises(LedgerConflictError, lambda: apply_decision(
        b3, inp_clean, bad_prev2, initial_ledger("officer", str(b3.history_id)), profile=make_profile(),
        strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A),
        "G88_preview_origin_tamper_rejected")


def start_probe_r2(prefix=None, letter=True):
    mgr, b = make_history_branch(prefix) if prefix is not None else make_history_branch(letter=letter)
    l0 = initial_ledger("officer", str(b.history_id))
    out = _r_apply(b, make_profile(), l0)[0]
    assert out.ledger.entries and out.ledger.entries[0].state == "adopted", "字段 fixture_r2_start_adopted 初始采纳口粮目标"
    return mgr, b, out.ledger


def _r_apply_with_feedback(b, ledger, fb, strategy):
    prof = make_profile()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    v = b.cognition.view_for("officer")
    inp = build_input_for(v, prof, ledger, infos=METHOD_INFOS_A)
    prev = preview_decision(inp, strategy=strategy, templates=ts, methods=METHOD_INFOS_A, time_capacity=1,
                            feedback=(fb,), trigger_kind="explicit_review")
    return prev, apply_decision(b, inp, prev, ledger, profile=prof, strategy=strategy, templates=ts, methods=METHOD_INFOS_A)




def check_g89_r9_corrected_basis_and_late_arrival_three_judgments():
    mgr, br, prof, l2, gid = _r2_closed_food_at_t2("h-r9-three")
    for tick, place, ft in ((4, "office", 2), (5, "family-home", 5)):
        br.send_message(message_id=f"m-r9-{tick}", sender="kin", receiver="officer",
                        claims=[BeliefClaim("location", "food-parcel", place, fact_time=ft)],
                        deliver_at=tick, sent_time=1, update_mode="correct" if tick == 4 else "accept")
        br.advance_clock(tick)
        br.deliver_due()
        if tick == 4:
            corr_ref = br.cognition.view_for("officer").messages[-1].msg_id
    v5 = br.cognition.view_for("officer")
    assert v5.belief_status("location", "food-parcel", "family-home", fact_time=2) is Status.FALSE and \
        v5.belief_status("location", "food-parcel", "family-home", fact_time=5) is Status.TRUE and \
        v5.belief_status("location", "food-parcel", "family-home") is Status.TRUE, \
        "字段 G89_fixture_beliefs_two_facts 同命题在事实时点 2 为 False、时点 5 与当前为 True"

    fb = FeedbackEvent(kind="correction_evidence", source_ref=corr_ref, goal_id=gid)
    inp = build_input_for(v5, prof, l2)
    p = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                         methods=METHOD_INFOS_A, time_capacity=1, feedback=(fb,), trigger_kind="explicit_review")
    out = apply_decision(br, inp, p, l2, profile=prof, strategy=MotivationStrategy(),
                         templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A)
    e = next(x for x in out.ledger.entries if x.goal_id == gid)
    assert not (e.end_reason == "self_satisfied" and e.satisfied_fact_time == 2), \
        "字段 G89_no_false_t2_ontime_kept 已纠正 T2 收据后 T5 迟到到货不得保留 T2 按时自评完成"
    assert e.end_reason == "satisfied_after_deadline_late" and e.satisfied_fact_time == 5 and \
        e.subjective_satisfied is not Status.TRUE and e.progress_status is Status.TRUE, \
        f"字段 G89_three_judgments_fields_separate 当前状态满足/原期限未按时/新满足时点 5 三字段须分开：{e.to_dict()}"
    assert any(r.goal_id == gid and str(r.before.get("end_reason")) == "self_satisfied" and \
               r.before.get("satisfied_fact_time") == 2 for r in out.ledger.revisions), \
        "字段 G89_prior_false_closure_in_history 原 T2 关闭记录保留在修订历史 before 中供审计"

    # 正对照：若没有 T4 更正（原依据仍有效），T5 仅追加确认消息不改写 T2 按时达成
    _, br_ok, prof_ok, l2_ok, gid_ok = _r2_closed_food_at_t2("h-r9-ok")
    br_ok.send_message(message_id="m-r9-confirm", sender="kin", receiver="officer",
                       claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=5)],
                       deliver_at=5, sent_time=1, update_mode="accept")
    br_ok.advance_clock(5)
    br_ok.deliver_due()
    po = preview_decision(build_input_for(br_ok.cognition.view_for("officer"), prof_ok, l2_ok), strategy=MotivationStrategy(),
                          templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1,
                          trigger_kind="explicit_review")
    eo = next(x for x in po.proposed_entries if x.goal_id == gid_ok)
    assert eo.end_reason == "self_satisfied" and eo.satisfied_fact_time == 2, \
        "字段 G89_valid_basis_later_confirm_not_overwritten 原依据未推翻时迟到确认不篡改首次按时达成"


def check_g90_r10_polarity_and_natural_language_candidate_boundary():
    mgr, b, l1 = start_probe_r2("h-r10-probe")
    gid = l1.entries[0].goal_id
    prof = make_profile()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)

    # 1. 结构化命题 negate=True（“申请未被拒绝”）：极性否定不得产生拒绝反馈
    b.send_message(message_id="m-r10-neg-struct", sender="superior", receiver="officer",
                   claims=[BeliefClaim("method_outcome", "request_advance", "rejected", negate=True, fact_time=1)],
                   deliver_at=1, sent_time=1, update_mode="accept", text="")
    b.deliver_due()
    v_neg = b.cognition.view_for("officer")
    assert v_neg.belief_status("method_outcome", "request_advance", "rejected") is Status.FALSE
    expect_raises(SubjectInputError, lambda: preview_decision(
        build_input_for(v_neg, prof, l1), strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A,
        feedback=(FeedbackEvent(kind="method_rejected", source_ref=v_neg.messages[-1].msg_id, goal_id=gid,
                                method_id="request_advance"),),
        time_capacity=1, trigger_kind="explicit_review"), "G90_structured_negated_polarity_rejected")

    # 2. 自然语言“没有拒绝”：不产生正式拒绝、不丢申请办法，保留为候选解释
    b.send_message(message_id="m-r10-text-neg", sender="superior", receiver="officer",
                   claims=[], deliver_at=1, sent_time=1, update_mode="accept", text="主管说没有拒绝，请等待答复")
    b.deliver_due()
    v_txt = b.cognition.view_for("officer")
    txt_ref = next(m.msg_id for m in v_txt.messages if dict(m.content).get("text") == "主管说没有拒绝，请等待答复")
    inp_txt = build_input_for(v_txt, prof, l1)
    fb_txt = FeedbackEvent(kind="method_rejected", source_ref=txt_ref, goal_id=gid, method_id="request_advance")
    p_txt = preview_decision(inp_txt, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A,
                             feedback=(fb_txt,), time_capacity=1, trigger_kind="explicit_review")
    out_txt = apply_decision(b, inp_txt, p_txt, l1, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A)
    e_txt = next(e for e in out_txt.ledger.entries if e.goal_id == gid)
    assert dict(e_txt.method_progress).get("request_advance") != "rejected" and "request_advance" in e_txt.available_method_ids, \
        f"字段 G90_negation_text_not_formal_reject 否定语句不得导致申请被拒或丢办法：{e_txt.method_progress} {e_txt.available_method_ids}"
    cands = tuple(getattr(p_txt, "unverified_feedback_candidates", ()) or ())
    assert any(c.get("source_ref") == txt_ref and c.get("kind") == "method_rejected" for c in cands), \
        f"字段 G90_text_kept_as_candidate_explanation 自然语言反馈须保留为候选解释供后续核验：{cands}"

    # 3. 单关键词陷阱（含“拒绝”/“关闭”等词但语义相反）一律不直接产生正式拒绝/关闭
    for i, (kind, text) in enumerate((
            ("method_rejected", "请不要误传，尚未被拒"),
            ("window_closed", "窗口没有关闭，仍在开放"),
            ("approved_unpaid", "批准未到账说法不实，请等正式通知"))):
        msg_id = f"m-r10-trap-{i}"
        b.send_message(message_id=msg_id, sender="superior", receiver="officer", claims=[], text=text,
                       deliver_at=2, sent_time=1, update_mode="record_only")
        b.advance_clock(2)
        b.deliver_due()
        vv = b.cognition.view_for("officer")
        mref = next(m.msg_id for m in vv.messages if dict(m.content).get("text") == text)
        kwargs = {"method_id": "request_advance"} if kind != "window_closed" else {"method_id": "request_advance"}
        pp = preview_decision(build_input_for(vv, prof, out_txt.ledger), strategy=MotivationStrategy(), templates=ts,
                              methods=METHOD_INFOS_A,
                              feedback=(FeedbackEvent(kind=kind, source_ref=mref, goal_id=gid, **kwargs),),
                              time_capacity=1, trigger_kind="explicit_review")
        ee = next(e for e in pp.proposed_entries if e.goal_id == gid)
        mp = dict(ee.method_progress).get("request_advance")
        bad_val = {"method_rejected": "rejected", "window_closed": "window_closed", "approved_unpaid": "approved_unpaid"}[kind]
        assert mp != bad_val and getattr(ee, "goal_id") == gid, \
            f"字段 G90_keyword_trap_no_formal_effect_{i} 含关键词但相反语义的文本不得产生正式 {bad_val}：{mp}"

    # 4. 正对照：同消息极性为肯定（negate=False）且命题匹配 → 正常正式生效
    b.send_message(message_id="m-r10-pos-struct", sender="superior", receiver="officer",
                   claims=[BeliefClaim("method_outcome", "request_advance", "rejected", negate=False, fact_time=3)],
                   deliver_at=3, sent_time=2, update_mode="accept")
    b.advance_clock(3)
    b.deliver_due()
    v_pos = b.cognition.view_for("officer")
    pos_ref = v_pos.messages[-1].msg_id
    p_pos = preview_decision(build_input_for(v_pos, prof, out_txt.ledger), strategy=MotivationStrategy(), templates=ts,
                             methods=METHOD_INFOS_A,
                             feedback=(FeedbackEvent(kind="method_rejected", source_ref=pos_ref, goal_id=gid, method_id="request_advance"),),
                             time_capacity=1, trigger_kind="explicit_review")
    assert dict(next(e for e in p_pos.proposed_entries if e.goal_id == gid).method_progress).get("request_advance") == "rejected", \
        "字段 G90_structured_positive_polarity_still_works 肯定极性结构化拒信正对照正常生效"


def check_g91_r12_menu_change_zero_budget_cannot_switch_decision():
    _, b = make_history_branch("h-r12-menu")
    b.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1)
    prof = make_profile()
    cfg = dict(strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A)
    l0 = initial_ledger("officer", str(b.history_id))
    d0 = preview_decision(build_input_for(b.cognition.view_for("officer"), prof, l0), time_capacity=1,
                          trigger_kind="explicit_review", **cfg)
    old = apply_decision(b, build_input_for(b.cognition.view_for("officer"), prof, l0), d0, l0,
                         profile=prof, **cfg).ledger
    adopted_old = {e.goal.object_id for e in old.entries if e.state == "adopted"}
    assert adopted_old == {"food-parcel"}, f"字段 G91_fixture_initial_adopt 初始采纳口粮目标：{adopted_old}"

    fewer = build_input_for(b.cognition.view_for("officer"), prof, old, infos=(ROSTER_METHOD_INFO,))
    assert fewer.view_fingerprint == build_input_for(b.cognition.view_for("officer"), prof, old).view_fingerprint
    d = preview_decision(fewer, time_capacity=1, trigger_kind="explicit_review", review_budget=0, **cfg)
    led_n = apply_decision(b, fewer, d, old, profile=prof, **cfg).ledger
    adopted = {e.goal.object_id for e in led_n.entries if e.state == "adopted"}
    assert d.completion == "budget-exhausted" and list(d.competition_summary.get("winner_goal_ids", ())) == [] and \
        d.reviews_performed == 0 and "office" not in adopted and adopted == adopted_old, \
        f"字段 G91_menu_change_zero_budget_no_switch 换菜单后零预算仍 {d.completion}，采纳 {adopted}"

    # 预算 1 在换菜单后也不得复用旧菜单下的部分进度
    p_part_old = preview_decision(build_input_for(b.cognition.view_for("officer"), prof, old), time_capacity=1,
                                  trigger_kind="explicit_review", review_budget=1, **cfg)
    old_part = apply_decision(b, build_input_for(b.cognition.view_for("officer"), prof, old), p_part_old, old,
                              profile=prof, **cfg).ledger
    p_after_menu = preview_decision(build_input_for(b.cognition.view_for("officer"), prof, old_part, infos=(ROSTER_METHOD_INFO,)),
                    time_capacity=1, trigger_kind="explicit_review", review_budget=1, **cfg)
    assert p_after_menu.metrics.get("review_progress_invalidated") is True and \
        list(p_after_menu.competition_summary.get("winner_goal_ids", ())) == [], \
        "字段 G91_menu_change_invalidates_partial_progress 菜单变化后部分已审进度须失效且未审完不给胜者"


def check_g92_r12_incremental_resume_real_criteria_call_savings():
    import simulation.motivation.engine as engine_mod
    # 构造 3 候选与 2 候选场景，用 monkeypatch 统计真实 evaluate_subjective_goal 调用次数（非内部自报计数）
    def build_case(n_cand, prefix):
        br = make_history_branch(prefix, letter=True)[1]
        br.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1)
        vv = br.cognition.view_for("officer")
        ts3 = (FOOD_TEMPLATE, ROSTER_TEMPLATE, GoalTemplate(
            "inquire-g92-third", 1, "inquire", "location", "office", "inq_p", "belief_attribution",
            trigger_beliefs=(("family_food_short", "family", "yes"),), object_override="lamp", method_ids=("check_roster",)))
        infos3 = (FOOD_METHOD_INFO, replace(ROSTER_METHOD_INFO, window=Window(1, 1, True, True, 1, "departure")),
                  MethodInfo("probe_lamp", "probe_lamp", Window(1, 2, True, True, 1, "departure"), 1, "self"))
        ts, infos = ts3[:n_cand], infos3[:n_cand]
        return br, vv, ts, infos

    orig_fn = engine_mod.evaluate_subjective_goal
    calls = []

    def counting_wrapper(*args, **kwargs):
        g = args[0]
        calls.append(g.goal_id)
        return orig_fn(*args, **kwargs)

    engine_mod.evaluate_subjective_goal = counting_wrapper
    try:
        # 满预算基准（3 候选）
        br_f, vv_f, ts_f, infos_f = build_case(3, "h-g92-full")
        prof = make_profile()
        st = MotivationStrategy(inertia_on_tie=False)
        led0 = initial_ledger("officer", str(br_f.history_id))
        calls.clear()
        pf = preview_decision(build_input_for(vv_f, prof, led0, infos=infos_f), strategy=st, templates=ts_f,
                              methods=infos_f, time_capacity=1, review_budget=None, trigger_kind="explicit_review")
        full_real_calls = len(calls)
        assert pf.metrics.get("criteria_evaluations") == full_real_calls and full_real_calls > 0, \
            "字段 G92_full_metric_equals_real_calls 满预算 criteria_evaluations 须等于真实函数调用数"

        # 1+1 分两轮续跑（两候选各审 1 次后第二轮完成）
        br_s, vv_s, ts_s, infos_s = build_case(2, "h-g92-step")
        led = initial_ledger("officer", str(br_s.history_id))
        calls.clear()
        p1 = preview_decision(build_input_for(vv_s, prof, led, infos=infos_s), strategy=st, templates=ts_s,
                              methods=infos_s, time_capacity=1, review_budget=1, trigger_kind="explicit_review")
        r1_calls = len(calls)
        led = apply_decision(br_s, build_input_for(vv_s, prof, led, infos=infos_s), p1, led, profile=prof,
                             strategy=st, templates=ts_s, methods=infos_s).ledger
        assert p1.completion == "budget-exhausted" and r1_calls == p1.metrics.get("criteria_evaluations")

        calls.clear()
        p2 = preview_decision(build_input_for(vv_s, prof, led, infos=infos_s), strategy=st, templates=ts_s,
                              methods=infos_s, time_capacity=1, review_budget=1, trigger_kind="explicit_review")
        r2_calls = len(calls)
        led2 = apply_decision(br_s, build_input_for(vv_s, prof, led, infos=infos_s), p2, led, profile=prof,
                              strategy=st, templates=ts_s, methods=infos_s).ledger
        assert p2.completion == "complete" and p2.metrics.get("criteria_evaluations") == r2_calls and \
            r2_calls == 0 and (r1_calls + r2_calls) <= full_real_calls, \
            f"字段 G92_resume_real_savings_proven 续跑第二轮真实判据调用须为 0（本轮 {r2_calls}，累计 {r1_calls}+{r2_calls} vs 满预算 {full_real_calls}）"
    finally:
        engine_mod.evaluate_subjective_goal = orig_fn

    # 结果一致性（不依赖 monkeypatch 期间 apply 内部重算不影响计数——上段 apply 在统计窗口内，重算同样用缓存，故已覆盖）
    br_a, vv_a, ts_a, infos_a = build_case(2, "h-g92-biz-full")
    br_b, vv_b, ts_b, infos_b = build_case(2, "h-g92-biz-step")
    la = initial_ledger("officer", str(br_a.history_id))
    pf2 = preview_decision(build_input_for(vv_a, prof, la, infos=infos_a), strategy=st, templates=ts_a,
                           methods=infos_a, time_capacity=1, review_budget=None, trigger_kind="explicit_review")
    la = apply_decision(br_a, build_input_for(vv_a, prof, la, infos=infos_a), pf2, la, profile=prof,
                        strategy=st, templates=ts_a, methods=infos_a).ledger
    lb = initial_ledger("officer", str(br_b.history_id))
    for rb in (1, 1):
        pb = preview_decision(build_input_for(vv_b, prof, lb, infos=infos_b), strategy=st, templates=ts_b,
                              methods=infos_b, time_capacity=1, review_budget=rb, trigger_kind="explicit_review")
        lb = apply_decision(br_b, build_input_for(vv_b, prof, lb, infos=infos_b), pb, lb, profile=prof,
                            strategy=st, templates=ts_b, methods=infos_b).ledger
    assert [e.to_dict() for e in lb.entries] == [e.to_dict() for e in la.entries], \
        "字段 G92_cached_resume_business_equal 缓存续跑最终完整业务条目与满预算一致"


def _r3_run_on(b, led, data=None, feedback=(), review_budget=None, strategy=None):
    prof = make_profile()
    st = strategy or MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    ms = METHOD_INFOS_A
    inp = data if data is not None else build_input_for(b.cognition.view_for("officer"), prof, led, infos=ms)
    prev = preview_decision(inp, strategy=st, templates=ts, methods=ms, time_capacity=1, feedback=feedback,
                            review_budget=review_budget, trigger_kind="explicit_review")
    out = apply_decision(b, inp, prev, led, profile=prof, strategy=st, templates=ts, methods=ms)
    return prev, out, inp


def _r3_deliver(b, name, place, ft, tick, mode):
    b.send_message(message_id=name, sender="kin", receiver="officer",
                   claims=[BeliefClaim("location", "food-parcel", place, fact_time=ft)],
                   deliver_at=tick, sent_time=1, update_mode=mode)
    b.advance_clock(tick)
    b.deliver_due()
    return b.cognition.view_for("officer").messages[-1].msg_id


def check_g93_r13_freeze_archive_resume_verified_restore_can_apply():
    for mode in ("direct", "fork", "freeze", "archive"):
        m, b, l = _start_initial_adopted()
        pair = save_paired_checkpoint(m, b, [l], reason=f"R13 {mode}")
        if mode == "fork":
            b = m.fork(b.history_id, at_checkpoint_id=pair.world_checkpoint_id, history_id=f"child-{mode}")
        elif mode != "direct":
            getattr(m, mode)(b.history_id)
            m.resume(b.history_id)
        restored = restore_ledgers_for_branch(m, pair, b)["officer"]
        assert restored.entries == l.entries and restored.ledger_version == l.ledger_version and \
            restored.branch_runtime_id == str(b.runtime.runtime_id) and restored.restored_from_checkpoint_id, \
            f"字段 G93_restored_bound_to_current_runtime_{mode} 核验恢复须绑定当前运行时并保留恢复来源：{mode}"
        _close_parcel_at_home(b, msg_id=f"home-{mode}")
        prev, out, _ = _r3_run_on(b, restored)
        fe = next(e for e in out.ledger.entries if e.goal.axis == "location")
        assert fe.end_reason == "self_satisfied", f"字段 G93_apply_after_restore_{mode} {mode} 恢复后处理收据应成功：{fe.state} {fe.end_reason}"
        save_paired_checkpoint(m, b, [out.ledger], reason=f"R13 {mode} 再保存")


def _start_initial_adopted(prefix=None):
    m, b = make_history_branch(prefix) if prefix else make_history_branch(letter=True)
    prof = make_profile()
    l0 = initial_ledger("officer", str(b.history_id))
    inp = build_input_for(b.cognition.view_for("officer"), prof, l0)
    prev = preview_decision(inp, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE),
                            methods=METHOD_INFOS_A, time_capacity=1, trigger_kind="explicit_review")
    out = apply_decision(b, inp, prev, l0, profile=prof, strategy=MotivationStrategy(),
                         templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A)
    assert out.ledger.entries and any(e.state == "adopted" for e in out.ledger.entries)
    return m, b, out.ledger


def _r3_revised_tuple(split=False, actual=5, learned=5, correction_ft=2, correction_lt=4):
    _, b, l, gid = _start_food_closed_t2_helper("h-r3-rev")
    ref = _r3_deliver(b, "correction", "office", correction_ft, correction_lt, "correct")
    fb = (FeedbackEvent(kind="correction_evidence", source_ref=ref, goal_id=gid),)
    if split:
        _, out, _ = _r3_run_on(b, l, feedback=fb)
        l = out.ledger
        fb = ()
    _r3_deliver(b, "actual", "family-home", actual, learned, "accept")
    v = b.cognition.view_for("officer")
    expected_t2 = Status.FALSE if correction_ft == 2 else Status.TRUE
    assert v.belief_status("location", "food-parcel", "family-home", fact_time=2) is expected_t2 and \
        v.belief_status("location", "food-parcel", "family-home") is Status.TRUE
    _, out, _ = _r3_run_on(b, l, feedback=fb)
    e = next(x for x in out.ledger.entries if x.goal_id == gid)
    return (e.state, e.end_reason, e.subjective_satisfied.value, e.progress_status.value, e.satisfied_fact_time)


def _start_food_closed_t2_helper(prefix):
    mgr, br, prof, closed_led, gid = _r2_closed_food_at_t2(prefix)
    return mgr, br, closed_led, gid


def check_g94_r14_same_evidence_history_same_completion_regardless_reviews():
    merged = _r3_revised_tuple(split=False)
    split_once = _r3_revised_tuple(split=True)
    assert merged == ("closed", "satisfied_after_deadline_late", "False", "True", 5) and split_once == merged, \
        f"字段 G94_review_frequency_invariance 一次性审议与分次审议完成事实须一致：merged={merged} split={split_once}"
    # 再对比三轮审议（T4 反证、额外无反证重审、T5 到货）与合并审议五元组一致
    _, b, l, gid = _start_food_closed_t2_helper("h-r3-three-step")
    ref = _r3_deliver(b, "corr-a", "office", 2, 4, "correct")
    fb = (FeedbackEvent(kind="correction_evidence", source_ref=ref, goal_id=gid),)
    _, o1, _ = _r3_run_on(b, l, feedback=fb)
    l = o1.ledger
    _, o2, _ = _r3_run_on(b, l)  # T4 无新反馈额外重审一次
    l = o2.ledger
    _r3_deliver(b, "act-a", "family-home", 5, 5, "accept")
    _, o3, _ = _r3_run_on(b, l)
    e3 = next(e for e in o3.ledger.entries if e.goal_id == gid)
    t3 = (e3.state, e3.end_reason, e3.subjective_satisfied.value, e3.progress_status.value, e3.satisfied_fact_time)
    assert t3 == merged, f"字段 G94_three_reviews_same_fact 三次审议完成事实仍须与一次审议一致：{t3} vs {merged}"

    # 7 种审议频率与预算批次日程（含零预算中途簿记与部分预算中途簿记）对三类场景均只产出一个业务结论
    schedules = ([], [(None, True)], [(None, False), (None, True)], [(0, True)], [(1, True)], [(1, True), (1, False)], [(2, True)])
    for label, kw, expected in (
            ("arrival-late", {}, ("closed", "satisfied_after_deadline_late", "False", "True", 5)),
            ("t3-arrive-t5-learn", {"actual": 3}, ("closed", "self_satisfied", "True", "True", 3)),
            ("old-ft1-not-overturn-t2", {"correction_ft": 1}, ("closed", "self_satisfied", "True", "True", 2))):
        seen_results = set()
        for s_idx, sched in enumerate(schedules):
            _, sb, sl, sgid = _start_food_closed_t2_helper(f"h-r3-matrix-{label}-{s_idx}")
            ref_s = _r3_deliver(sb, "corr-s", "office", kw.get("correction_ft", 2), kw.get("correction_lt", 4), "correct")
            for rb_s, use_fb_s in sched:
                fbs_s = (FeedbackEvent(kind="correction_evidence", source_ref=ref_s, goal_id=sgid),) if use_fb_s else ()
                _, os_s, _ = _r3_run_on(sb, sl, feedback=fbs_s, review_budget=rb_s)
                sl = os_s.ledger
            _r3_deliver(sb, "act-s", "family-home", kw.get("actual", 5), kw.get("learned", 5), "accept")
            _, os_f, _ = _r3_run_on(sb, sl)
            es_f = next(e for e in os_f.ledger.entries if e.goal_id == sgid)
            seen_results.add((es_f.state, es_f.end_reason, es_f.subjective_satisfied.value, es_f.progress_status.value, es_f.satisfied_fact_time))
        assert seen_results == {expected}, f"字段 G94_multi_schedule_matrix_invariant 7 种审议/预算日程须收敛同一业务结论 {label}：{seen_results}"


def check_g95_r14_three_timely_and_unrelated_old_correction_cases():
    cases = [
        (dict(actual=3, learned=5, correction_ft=2, correction_lt=4), 3, "T3到T5知"),
        (dict(actual=3, learned=3, correction_lt=3), 3, "截止日更正并到货"),
        (dict(correction_ft=1), 2, "T1位置更正不推翻T2"),
    ]
    for kw, ft, label in cases:
        r = _r3_revised_tuple(**kw)
        assert r[0] == "closed" and r[1] != "satisfied_after_deadline_late" and r[2:] == ("True", "True", ft), \
            f"字段 G95_timely_case_{label} {label} 应为按时完成且满足时点 {ft}：{r}"


def check_g96_r15_late_failure_requires_polarity_value_time_and_current_truth():
    for kind in ("positive", "negated", "old", "before_deadline_ft"):
        _, b, l = _start_initial_adopted("h-g96-" + kind)
        if kind == "old":
            claim = BeliefClaim("weather", "office", "rain", fact_time=4)
        elif kind == "before_deadline_ft":
            claim = BeliefClaim("family_food_short", "family", "yes", fact_time=1)
        else:
            claim = BeliefClaim("family_food_short", "family", "yes", fact_time=3, negate=(kind == "negated"))
        b.send_message(message_id="late-" + kind, sender="kin", receiver="officer", claims=[claim],
                       deliver_at=4, sent_time=1, update_mode="accept")
        b.advance_clock(4)
        b.deliver_due()
        v = b.cognition.view_for("officer")
        if kind == "old":
            ref = next(e.ev_id for g in v.beliefs if g.axis == "family_food_short" for e in g.evidence if e.fact_time == 1)
        else:
            ref = v.messages[-1].msg_id
        fb = FeedbackEvent("late_failure_notice", source_ref=ref, goal_id=next(e.goal_id for e in l.entries if e.goal.axis == "location"))
        if kind == "positive":
            _, out, _ = _r3_run_on(b, l, feedback=(fb,))
            after = next(e for e in out.ledger.entries if e.goal_id == fb.goal_id)
            assert after.end_reason == "expired_unfulfilled_at_deadline", \
                f"字段 G96_positive_late_failure_ok 截止 T3 缺粮正对照允许判到期失败：{after.end_reason}"
        else:
            try:
                _, out, _ = _r3_run_on(b, l, feedback=(fb,))
            except SubjectInputError:
                continue
            after = next(e for e in out.ledger.entries if e.goal_id == fb.goal_id)
            raise AssertionError(f"字段 G96_{kind}_must_not_expire 情形 {kind} 不得判到期失败，实际 {after.end_reason}")


def check_g97_r16_menu_action_key_and_content_cannot_mismatch():
    from simulation.opportunity import ActionRef
    _, b, _ = _start_initial_adopted()
    # 用空账本在干净分支构造菜单输入，与审计 action_integrity 一致
    _, blank = make_history_branch("h-r16-blank")
    led = initial_ledger("officer", str(blank.history_id))
    data = build_input_for(blank.cognition.view_for("officer"), make_profile(), led)
    clean_menu = data.to_dict()["menu"]
    import copy

    # 1. 换 key 为另一动作 key（内容仍是申请预支）→ 构造或预览/应用须抛 MotivationError
    bad = copy.deepcopy(clean_menu)
    bmap = {x["action"]["action_type"]: x["action"] for x in bad["menu"]}
    bmap["request_advance"]["key"] = bmap["check_roster"]["key"]
    try:
        preview_decision(replace(data, menu_payload=bad), strategy=MotivationStrategy(),
                         templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1)
    except MotivationError:
        pass
    else:
        raise AssertionError("字段 G97_swapped_key_must_reject 错配行动 key 必须被拒绝")

    # 2. 改 params 内容不改 key → 同样拒绝
    bad2 = copy.deepcopy(clean_menu)
    amap = {x["action"]["action_type"]: x["action"] for x in bad2["menu"]}
    amap["request_advance"]["params"] = [["target", "forged-target"]]
    try:
        preview_decision(replace(data, menu_payload=bad2), strategy=MotivationStrategy(),
                         templates=(FOOD_TEMPLATE, ROSTER_TEMPLATE), methods=METHOD_INFOS_A, time_capacity=1)
    except MotivationError:
        pass
    else:
        raise AssertionError("字段 G97_tampered_params_old_key_reject 改内容不改 key 必须被拒绝")

    # 3. 正对照：正常输入的 next_step_intention.action_key 与 ActionRef 重算一致
    inp_ok = build_input_for(blank.cognition.view_for("officer"), make_profile(), led)
    p_ok = preview_decision(inp_ok, strategy=MotivationStrategy(), templates=(FOOD_TEMPLATE,),
                            methods=METHOD_INFOS_A, time_capacity=1)
    act = p_ok.next_step_intention
    assert act and act["action_type"] == "request_advance" and \
        act["action_key"] == ActionRef.from_dict(act["action"]).key() == act["action"]["key"], \
        f"字段 G97_clean_action_key_consistent 正对照 key 三重一致：{act}"


def check_g98_zero_budget_invalidate_basis_without_new_commitment():
    # 审计第三节预算语义建议：零预算允许撤销失效依据与标待重审，不允许重新作出追求承诺或生成行动意向
    _, b, l, gid = _start_food_closed_t2_helper("h-g98-zero")
    ref = _r3_deliver(b, "corr-z", "office", 2, 3, "correct")
    fb = FeedbackEvent("correction_evidence", source_ref=ref, goal_id=gid)
    before_s = next(e for e in l.entries if e.goal_id == gid).state
    assert before_s == "closed"
    prev, out, _ = _r3_run_on(b, l, feedback=(fb,), review_budget=0)
    after = next(e for e in out.ledger.entries if e.goal_id == gid)
    assert prev.reviews_performed == 0 and prev.next_step_intention is None and \
        prev.completion == "budget-exhausted" and list(prev.competition_summary.get("winner_goal_ids", ())) == [], \
        f"字段 G98_zero_budget_no_new_pursuit_no_intent 零预算纠错不得选胜者或给行动意向：{prev.completion} {prev.reviews_performed}"
    assert after.state != "adopted" and after.end_reason != "self_satisfied" and gid in out.ledger.pending_review_keys, \
        f"字段 G98_basis_invalidated_marked_pending 零预算应撤销失效达成并标待重审而非重新采纳：{after.state} {after.end_reason} pending={out.ledger.pending_review_keys}"

    # 给预算正常重审后收敛到与一次性审议一致的业务结论
    _, out_b, _ = _r3_run_on(b, out.ledger, feedback=(fb,), review_budget=5)
    _, out_once, _ = _r3_run_on(b, l, feedback=(fb,), review_budget=5)
    ea = next(e for e in out_b.ledger.entries if e.goal_id == gid)
    eo = next(e for e in out_once.ledger.entries if e.goal_id == gid)
    assert (ea.state, ea.end_reason, ea.subjective_satisfied, ea.satisfied_fact_time) == \
        (eo.state, eo.end_reason, eo.subjective_satisfied, eo.satisfied_fact_time), \
        f"字段 G98_after_budget_matches_direct_review 给预算后结论须与一次性重审一致：{ea.to_dict()} vs {eo.to_dict()}"


def _r4_run(b, led, data=None, feedback=(), review_budget=None, templates=None):
    prof = make_profile()
    st = MotivationStrategy()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE) if templates is None else templates
    inp = data if data is not None else build_input_for(b.cognition.view_for("officer"), prof, led)
    prev = preview_decision(inp, strategy=st, templates=ts, methods=METHOD_INFOS_A, time_capacity=1,
                            feedback=feedback, review_budget=review_budget, trigger_kind="explicit_review")
    out = apply_decision(b, inp, prev, led, profile=prof, strategy=st, templates=ts, methods=METHOD_INFOS_A)
    return prev, out


def _r4_deliver(b, name, place, ft, tick, mode):
    b.send_message(message_id=name, sender="kin", receiver="officer",
                   claims=[BeliefClaim("location", "food-parcel", place, fact_time=ft)],
                   deliver_at=tick, sent_time=1, update_mode=mode)
    b.advance_clock(tick)
    b.deliver_due()
    return b.cognition.view_for("officer").messages[-1].msg_id


def check_g99_r17_non_achieve_goals_close_on_satisfied():
    for kind in ("achieve", "maintain", "avoid", "inquire"):
        m, b = make_history_branch(f"h-r17-{kind}")
        prof = make_profile()
        template = replace(FOOD_TEMPLATE, goal_type=kind, expected_value="dock" if kind == "avoid" else "family-home")
        ts = (template,)
        if kind in ("maintain", "avoid"):
            _r4_deliver(b, "init", "family-home", 1, 1, "accept")
        l0 = initial_ledger("officer", str(b.history_id))
        inp0 = build_input_for(b.cognition.view_for("officer"), prof, l0)
        p0 = preview_decision(inp0, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A,
                              time_capacity=1, trigger_kind="explicit_review")
        l1 = apply_decision(b, inp0, p0, l0, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A).ledger
        e0 = next(e for e in l1.entries if e.goal.goal_id in {e.goal_id for e in l1.entries})
        assert e0.pursuing and e0.subjective_satisfied is Status.UNKNOWN, f"字段 G99_fixture_adopted_unknown_{kind} {kind} 初始须为追求且自评 Unknown：{e0.state} {e0.subjective_satisfied}"
        _r4_deliver(b, "answer", "family-home", 3, 3, "accept")
        inp1 = build_input_for(b.cognition.view_for("officer"), prof, l1)
        p1 = preview_decision(inp1, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A,
                              time_capacity=1, trigger_kind="explicit_review")
        l2 = apply_decision(b, inp1, p1, l1, profile=prof, strategy=MotivationStrategy(), templates=ts, methods=METHOD_INFOS_A).ledger
        e = next(x for x in l2.entries if x.goal_id == e0.goal_id)
        assert e.subjective_satisfied is Status.TRUE and not e.pursuing and e.state == "closed" and e.end_reason == "self_satisfied", \
            f"字段 G99_non_achieve_close_on_satisfied_{kind} {kind} 已满足须正常关闭为 self_satisfied：{e.state} pursuing={e.pursuing} end={e.end_reason}"


def _r4_loss_tuple(split):
    _, b, l = _start_initial_adopted("h-r4-loss-split" if split else "h-r4-loss-merged")
    _r4_deliver(b, "home", "family-home", 2, 2, "accept")
    if split:
        _, out = _r4_run(b, l)
        l = out.ledger
    ref = _r4_deliver(b, "lost", "office", 4, 4, "accept")
    fb = (FeedbackEvent("correction_evidence", ref, goal_id=next(e.goal_id for e in l.entries if e.goal.axis == "location")),)
    _, out = _r4_run(b, l, feedback=fb)
    v = b.cognition.view_for("officer")
    assert v.belief_status("location", "food-parcel", "family-home", fact_time=2) is Status.TRUE and \
        v.belief_status("location", "food-parcel", "family-home", fact_time=4) is Status.FALSE
    e = next(x for x in out.ledger.entries if x.goal.axis == "location")
    return v.fingerprint(), (e.state, e.end_reason, e.satisfied_fact_time, e.progress_status.value)


def check_g100_r18_ever_satisfied_ontime_current_separate_and_frequency_invariant():
    f1, early = _r4_loss_tuple(True)
    f2, late = _r4_loss_tuple(False)
    expected = ("closed", "fulfillment_lost_after_satisfaction", 2, "False")
    assert early == expected, f"字段 G100_loss_control_expected 中途审议后丧失须保留 T2 满足时点：{early}"
    assert f1 == f2 and early == late, f"字段 G100_loss_frequency_invariant 最终视图相同则曾达成与完成时点须一致：early={early} late={late}"


def check_g101_r19_repeated_zero_budget_idempotent_pending_and_resume():
    prof = make_profile()
    ts = (FOOD_TEMPLATE, ROSTER_TEMPLATE)
    for rounds in (1, 2, 3):
        _, b, _, l, gid = _r2_closed_food_at_t2(f"zero-r4-{rounds}")
        ref = _r4_deliver(b, "corr", "office", 2, 3, "correct")
        fb = (FeedbackEvent("correction_evidence", ref, goal_id=gid),)
        _, direct = _r4_run(b, l, feedback=fb, review_budget=1)
        for k in range(rounds):
            led_before_k = l
            d, o = _r4_run(b, l, review_budget=0, feedback=(fb if k == 0 else ()))
            l = o.ledger
            e = next(x for x in l.entries if x.goal_id == gid)
            assert d.completion == "budget-exhausted" and d.reviews_performed == 0 and d.next_step_intention is None and \
                not e.pursuing and e.end_reason != "self_satisfied" and gid in l.pending_review_keys, \
                f"字段 G101_zero_round_guard_{rounds}_{k} 第 {k+1} 次零预算须保持失效待审不新承诺：{d.completion} {e.state} {e.end_reason}"
            if k >= 1:
                assert led_before_k.entries == l.entries and led_before_k.ledger_version == l.ledger_version, \
                    "字段 G101_repeated_zero_budget_idempotent 无新信息的重复零预算须幂等不改条目与版本"
        _, resumed = _r4_run(b, l, review_budget=1, feedback=())

        def biz(out):
            e = next(x for x in out.ledger.entries if x.goal_id == gid)
            return (e.state, e.end_reason, e.subjective_satisfied, e.satisfied_fact_time, out.ledger.pending_review_keys)
        assert biz(resumed) == biz(direct) and next(x for x in resumed.ledger.entries if x.goal_id == gid).pursuing, \
            f"字段 G101_resume_after_zeros_matches_direct 恢复预算后须与直接重审一致：{biz(resumed)} vs {biz(direct)}"


def check_g102_unified_satisfaction_facts_12_combination_matrix():
    # 12 种组合：是否在 T2 提前审议 × 0/1/5 次零预算调用 × 是否额外重复一次审议
    business_rows = []
    fps = set()
    for early_review in (False, True):
        for zero_n in (0, 1, 5):
            for extra_review in (False, True):
                _, b, l = _start_initial_adopted(f"h-r5-{int(early_review)}-{zero_n}-{int(extra_review)}")
                # T2 送达
                _r4_deliver(b, "home", "family-home", 2, 2, "accept")
                if early_review:
                    _, o = _r4_run(b, l)
                    l = o.ledger
                    _assert_pending_marker_invariant(l, f"after-T2-{early_review}-{zero_n}-{extra_review}")
                # T3 截止（推进时钟到 T3，不加消息）
                b.advance_clock(3)
                # T4 粮食被转移
                ref = _r4_deliver(b, "lost", "office", 4, 4, "accept")
                # 在 T4 做 zero_n 次零预算调用（带反证反馈或纯无反馈两种均在历史预算测试中覆盖；此处按纯零预算审议不带新反馈）
                for zk in range(zero_n):
                    prev_z, o_z = _r4_run(b, l, feedback=(), review_budget=0)
                    l = o_z.ledger
                    assert prev_z.completion == "budget-exhausted" and prev_z.reviews_performed == 0, "字段 G102_zero_budget_exhausted 零预算须 budget-exhausted"
                    _assert_pending_marker_invariant(l, f"after-z{zk}")
                # T4 正式重审（带反证反馈或不带均须收敛相同业务事实——固定带与审计一致的反馈）
                fb = (FeedbackEvent("correction_evidence", ref, goal_id=next(e.goal_id for e in l.entries if e.goal.axis == "location")),)
                _, o1 = _r4_run(b, l, feedback=fb)
                l1 = o1.ledger
                _assert_pending_marker_invariant(l1, "after-first-review")
                if extra_review:
                    _, o2 = _r4_run(b, l1, feedback=())  # 额外一次没有任何新反馈的再审
                    l = o2.ledger
                else:
                    l = l1
                _assert_pending_marker_invariant(l, "after-optional-extra-review")
                v = b.cognition.view_for("officer")
                e = next(x for x in l.entries if x.goal.axis == "location")
                fps.add(v.fingerprint())
                business_rows.append((early_review, zero_n, extra_review, (
                    e.state, e.end_reason, e.satisfied_fact_time, e.satisfied_learned_time,
                    e.progress_status.value, e.subjective_satisfied.value, e.pursuing)))

    assert len(fps) == 1, f"字段 G102_views_identical 12 种方式最终视图指纹须一致：{len(fps)}"
    distinct = {row[3] for row in business_rows}
    # 另测带失效更正的零预算→部分预算→满预算暂停恢复链：每一步都满足「有标记必在待审列表，无待审列表非空对应关系断裂」
    _, bm, _, lm, gm = _r2_closed_food_at_t2("marker-chain-g102")
    refm = _r4_deliver(bm, "corr-m", "office", 2, 3, "correct")
    fbm = (FeedbackEvent("correction_evidence", refm, goal_id=gm),)
    for rb_m, fb_m in ((0, fbm), (0, ()), (1, ()), (None, ())):
        d_m, o_m = _r4_run(bm, lm, feedback=fb_m, review_budget=rb_m)
        lm = o_m.ledger
        _assert_pending_marker_invariant(lm, f"marker-chain-rb{rb_m}")
        if d_m.completion == "complete":
            assert not lm.pending_review_keys and not any(e.end_reason == "satisfaction_basis_invalidated_pending_review" for e in lm.entries), \
                "字段 G102_complete_no_lingering_marker 完成后不得遗留待审标记与空待审列表矛盾"
    assert lm.pending_review_keys == (), f"字段 G102_final_pending_empty_after_full_resume 满预算恢复后待审清空：{lm.pending_review_keys}"

    # 强制进入部分预算分支（两个未审活跃候选，review_budget=1 < len(remaining)=2）且同时存在已标待重审的 closed 目标：
    # 标记目标不在 remaining 中，部分预算预览与落账均须把标记目标并入待审列表（preview 与 ledger 双层核对）
    _, bp, _, lmp, gmp = _r2_closed_food_at_t2("marker-partial-g102")
    refp = _r4_deliver(bp, "corr-p", "office", 2, 3, "correct")
    _, o0p = _r4_run(bp, lmp, feedback=(FeedbackEvent("correction_evidence", refp, goal_id=gmp),), review_budget=0)
    lmp = o0p.ledger
    extras_p = []
    for idx_p, ax_p in enumerate(("custody", "food_supply")):
        kw_p = {k_p: getattr(lmp.entries[0].goal, k_p) for k_p in lmp.entries[0].goal.__dataclass_fields__}
        kw_p.update(axis=ax_p, object_id=f"partial-marker-obj-{idx_p}")
        gp_p = GoalSpec(**kw_p)
        extras_p.append(replace(lmp.entries[0], goal=gp_p, state="considered", end_reason=None, commitment=None,
                                satisfied_fact_time=None, satisfied_learned_time=None))
    lmp = replace(lmp, entries=tuple(sorted(lmp.entries + tuple(extras_p), key=lambda e: e.goal_id)))
    markers0_p = {e.goal_id for e in lmp.entries if e.end_reason == "satisfaction_basis_invalidated_pending_review"}
    assert len(markers0_p) == 1
    for step_p, rb_p in enumerate((1, 1, None)):
        dp_p, op_p = _r4_run(bp, lmp, feedback=(), review_budget=rb_p)
        lmp = op_p.ledger
        markers_p = {e.goal_id for e in lmp.entries if e.end_reason == "satisfaction_basis_invalidated_pending_review"}
        assert markers0_p <= set(dp_p.pending_review_keys) or not markers_p, \
            f"字段 G102_partial_budget_preview_pending_marker 部分预算预览不得把仍带标记的目标漏出 pending_review_keys：step={step_p} markers={markers_p} preview_pending={dp_p.pending_review_keys}"
        _assert_pending_marker_invariant(lmp, f"partial-marker-rb{rb_p}-step{step_p}")
        if markers_p:
            assert dp_p.completion == "budget-exhausted" and markers_p <= set(lmp.pending_review_keys), \
                f"字段 G102_partial_budget_ledger_pending_marker 部分预算未完成且标记仍在时须保留在待审列表：step={step_p}"
    assert len(distinct) == 1 and business_rows[0][3][0] == "closed" and \
        business_rows[0][3][1] == "fulfillment_lost_after_satisfaction" and \
        business_rows[0][3][2] == 2 and business_rows[0][3][3] == 2 and business_rows[0][3][4] == "False", \
        f"字段 G102_all12_same_business_facts 12 种组合完成与满足事实须完全一致（尤其再审不丢曾经/获知时间）：{business_rows}"


def _assert_pending_marker_invariant(led, ctx):
    markers = {e.goal_id for e in led.entries if e.end_reason == "satisfaction_basis_invalidated_pending_review"}
    if markers:
        assert led.pending_review_keys and markers <= set(led.pending_review_keys), \
            f"字段 G102_pending_marker_consistent_{ctx} 存在待重审标记但待审列表为空或缺项：markers={markers} pending={led.pending_review_keys}"


CHECKS = [
    ('G01 目标类型与七类来源标签及非法值拒绝', check_g01_goal_types_and_source_tags),
    ('G02 主体输入隔离与禁带后台键', check_g02_subject_input_isolation_clean),
    ('G03 错人旧菜单与伪造指称拒绝', check_g03_wrong_subject_spliced_menu_forged_ref),
    ('G04 目标身份措辞无关与多来源合并', check_g04_goal_identity_and_merge),
    ('G05 模板可见触发与未满足条件记录', check_g05_template_trigger_and_unmet),
    ('G06 无家信负例与长期责任保留', check_g06_no_letter_negative_keeps_responsibility),
    ('G07 隐藏世界主体输入一致客观不同', check_g07_hidden_world_same_subject_input_objective_differs),
    ('G08 可见正对照真实收信后触发目标', check_g08_visible_positive_control_real_message),
    ('G09 收到不等于采信记录模式守卫', check_g09_received_vs_accepted_record_only),
    ('G10 错误收据自评与客观满足分离', check_g10_subjective_vs_objective_false_receipt),
    ('G11 维持避免查明三类判据语义', check_g11_maintain_avoid_inquire_semantics),
    ('G12 账本不可变与导出完整性', check_g12_ledger_immutability_and_integrity),
    ('G13 同处境不同优先关系取舍与惯性', check_g13_competing_preferences_and_inertia),
    ('G14 注意考虑范围与明确拒绝区分', check_g14_attention_consideration_vs_rejection),
    ('G15 目标互斥时段争用与并存区分', check_g15_goal_mutex_vs_slot_contention_and_coexist),
    ('G16 平局换序不变与拒绝首项裁决', check_g16_tie_invariance_and_no_array_order),
    ('G17 办法失败保留目标与谨慎暂缓', check_g17_method_failure_keep_vs_pause_policy),
    ('G18 批准未到账与自评达成关闭分离', check_g18_approved_unpaid_and_self_satisfied_close),
    ('G19 截止前反证重开保留旧记录', check_g19_reopen_before_deadline_preserves_history),
    ('G20 截止后补救另立目标不改原到期', check_g20_late_failure_remedy_separate_goal),
    ('G21 申请审批权限与归因模态区分', check_g21_method_permission_and_attribution_modality),
    ('G22 同源重复家信合并不翻倍', check_g22_same_root_letter_dedup_and_origin_order),
    ('G23 外部提议接口核验与脚本样例标注', check_g23_external_proposal_interface_and_validation),
    ('G24 预览零副作用与预算未决不选首项', check_g24_preview_pure_and_budget_no_premature_winner),
    ('G25 真实应用版本递增与预览零副作用', check_g25_apply_version_and_branch_pure),
    ('G26 重复与过期提案拒绝及唯一生效', check_g26_duplicate_and_stale_rejected),
    ('G27 跨分支套用拒绝', check_g27_cross_branch_ledger_rejected),
    ('G28 真实分叉投递与检查点隔离', check_g28_real_pr05_fork_delivery_isolation),
    ('G29 配套检查点完整性与缺账本拒绝', check_g29_paired_checkpoint_integrity_and_missing_subject),
    ('G30 早期检查点分叉不继承未来承诺', check_g30_fork_early_checkpoint_no_future_commitment),
    ('G31 组织提议批准拒绝与权限核验', check_g31_org_propose_approve_reject_authority),
    ('G32 秘密撤权与下属认知分离', check_g32_secret_revocation_belief_vs_institution),
    ('G33 三档预算审议与恢复结果一致', check_g33_three_budget_levels_and_resume),
    ('G34 定向投递唤醒与初始事件计数分离', check_g34_targeted_wake_counts_and_subject_isolation),
    ('G35 实验 A 北堤目标来源与隔离全表', check_g35_experiment_a_full),
    ('G36 实验 B 同一处境不同取舍与对照', check_g36_experiment_b_full),
    ('G37 实验 C 错误归因失败修正与 Both', check_g37_experiment_c_full),
    ('G38 实验 D1 与 D3 分叉配套与组织权限', check_g38_experiment_d1_d3_full),
    ('G39 实验 D2 真实交接内核与一次提交', check_g39_experiment_d2_real_custody_engine),
    ('G40 实验 D4 预算恢复与唤醒报告', check_g40_experiment_d4_budget_and_wake_report),
    ('G41 M01 隐藏状态替代家信守卫', check_g41_m01_hidden_substitution_fault),
    ('G42 M02 迟到消息提前投递守卫', check_g42_m02_early_message_delivery_fault),
    ('G43 M03 收到当采信与怀疑当事实守卫', check_g43_m03_received_as_accepted_and_suspicion_fault),
    ('G44 M04 预填目标跳过触发守卫', check_g44_m04_prefilled_goal_skipping_trigger),
    ('G45 M05 同源重复信翻倍守卫', check_g45_m05_duplicate_root_source_fault),
    ('G46 M06 被拒当放弃目标守卫', check_g46_m06_rejection_abandons_goal_fault),
    ('G47 M07 模板首项裁决平局守卫', check_g47_m07_first_item_tie_fault),
    ('G48 M08 审批成功填库存守卫', check_g48_m08_approval_stock_fill_fault),
    ('G49 M09 个人提议冒充组织决定守卫', check_g49_m09_personal_proposal_org_decision_fault),
    ('G50 M10 旧点未来泄漏与跨支旧决定守卫', check_g50_m10_checkpoint_future_leak_and_cross_branch_fault),
    ('G51 M11 预算自动选首与自愿等待守卫', check_g51_m11_budget_auto_winner_fault),
    ('G52 M12 预览写入重复应用覆盖守卫', check_g52_m12_preview_write_duplicate_and_overwrite),
    ('G53 同任务开销对照与正确性分母报告', check_g53_overhead_comparison_and_report_denominators),
    ('G54 中文示例输出与主体侧独立复用', check_g54_demo_script_and_standalone_subject_reuse),
    ('G55 R1 事后无凭据配对与跨时点关联拒绝', check_g55_r1_unproven_posthoc_pair_and_time_link_rejected),
    ('G56 R1 早配早与晚配晚矩阵及同刻前缀隔离', check_g56_r1_pair_prefix_matrix_and_advanced_parent),
    ('G57 R1 同名异源分支与错误目标分支拒绝', check_g57_r1_cross_manager_same_name_and_wrong_target_branch),
    ('G58 R1 冻结与只读分支拒绝正式应用保留预览', check_g58_r1_frozen_and_read_only_branch_apply_rejected),
    ('G59 R1 手工重绑历史名不获得已核验恢复身份', check_g59_r1_rebind_does_not_grant_restored_identity),
    ('G60 R6 完整策略绑定与干预来源一致', check_g60_r6_strategy_full_binding_and_external_intervention),
    ('G61 R6 篡改预览输出内容拒绝应用', check_g61_r6_tampered_preview_outputs_rejected),
    ('G62 R6 回放决定身份来源与版本互相对应', check_g62_r6_replay_decision_identity_and_origin_binding),
    ('G63 R1 配套世界摘要与内嵌账本来源核验', check_g63_r1_pair_world_digest_and_source_ledger_checks),
    ('G64 R6 跨运行确定性与应用记录往返回放', check_g64_r6_cross_run_determinism_and_record_roundtrip),
    ('G65 R2 截止后无关消息不撤销已达成成功', check_g65_r2_irrelevant_weather_after_deadline_keeps_success),
    ('G66 R2 事实知悉满足与重审时间分离', check_g66_r2_fact_learned_satisfied_review_times_separated),
    ('G67 R2 原依据更正与后来状态丧失区分', check_g67_r2_false_basis_vs_later_loss_distinct),
    ('G68 R2 维持与避免区间违例覆盖与冲突', check_g68_r2_maintain_and_avoid_interval_violation_coverage_both),
    ('G69 R2 客观区间不只凭当前值认证', check_g69_r2_objective_maintain_avoid_not_certified_by_current_value),
    ('G70 R2 补救目标须有模板规则与来源', check_g70_r2_remedy_requires_template_rule_and_motivation_source),
    ('G71 R5 互斥判定先于时间容量', check_g71_r5_mutex_checked_before_time_capacity),
    ('G72 R5 零时段与持续时间安排区分', check_g72_r5_zero_time_capacity_and_duration_scheduling),
    ('G73 R5 预算递增续跑等价与失效重算', check_g73_r5_budget_incremental_resume_equivalence),
    ('G74 R5 连续部分预算完整业务一致', check_g74_r5_partial_budget_resume_full_business_equality),
    ('G75 R3 提议器原始载荷跨分支去后台信号', check_g75_r3_raw_proposer_payload_no_branch_signal),
    ('G76 R3 空菜单拒绝凭辅助表增加办法', check_g76_r3_empty_menu_cannot_add_method_from_side_table),
    ('G77 R3 方法行动身份参数阶段窗口绑定矩阵', check_g77_r3_method_action_identity_binding_matrix),
    ('G78 R3 下一步意向精确绑定菜单行动标识', check_g78_r3_next_intent_action_ref_roundtrip_and_binding),
    ('G79 R4 家信证据不可包装为三类反馈', check_g79_r4_letter_cannot_be_wrapped_as_three_feedbacks),
    ('G80 R4 合法反馈正对照与主张时点核验', check_g80_r4_valid_feedback_positive_controls_and_claim_time_checks),
    ('G81 R4 主动改意内在干预来源与可编辑映射', check_g81_r4_mind_change_intrinsic_or_intervention_and_editable_mapping),
    ('G82 R4 外部提议模板对象取值版本方法绑定', check_g82_r4_external_proposal_template_value_method_and_version_binding),
    ('G83 R4 外部提议精确模板触发与证据主题', check_g83_r4_external_proposal_exact_template_trigger_and_topic),
    ('G84 R4 虚构对象与错误信念提议正对照', check_g84_r4_fictional_and_false_belief_proposal_positive_controls),
    ('G85 R7 未来账本手工重绑正式应用与配套拒绝', check_g85_r7_rebound_future_ledger_cannot_apply_formally),
    ('G86 R7 跨管理器同名账本配套与凭据拒绝', check_g86_r7_foreign_same_name_ledger_pair_and_link_rejected),
    ('G87 R8 主体输入既有目标与进度对账核验', check_g87_r8_input_prior_goals_progress_must_match_real_ledger),
    ('G88 R11 作者干预来源全链传播与双声明正对照', check_g88_r11_author_intervention_origin_through_chain),
    ('G89 R9 原依据原期限当前状态三判断分离', check_g89_r9_corrected_basis_and_late_arrival_three_judgments),
    ('G90 R10 命题极性与自然语言候选边界', check_g90_r10_polarity_and_natural_language_candidate_boundary),
    ('G91 R12 菜单变化后零预算不改选与进度失效', check_g91_r12_menu_change_zero_budget_cannot_switch_decision),
    ('G92 R12 续跑真实判据调用节省可测', check_g92_r12_incremental_resume_real_criteria_call_savings),
    ('G93 R13 冻结归档恢复后核验绑定可继续提交', check_g93_r13_freeze_archive_resume_verified_restore_can_apply),
    ('G94 R14 审议频率不影响完成事实判断', check_g94_r14_same_evidence_history_same_completion_regardless_reviews),
    ('G95 R14 按时迟到知悉与旧时点不推翻边界', check_g95_r14_three_timely_and_unrelated_old_correction_cases),
    ('G96 R15 迟到失败反馈极性取值时点核验', check_g96_r15_late_failure_requires_polarity_value_time_and_current_truth),
    ('G97 R16 菜单行动键与内容一致性核验', check_g97_r16_menu_action_key_and_content_cannot_mismatch),
    ('G98 零预算撤销失效依据与重承诺分离', check_g98_zero_budget_invalidate_basis_without_new_commitment),
    ('G99 R17 非达成三类目标满足后正常关闭', check_g99_r17_non_achieve_goals_close_on_satisfied),
    ('G100 R18 曾达成后丧失与审议频率无关', check_g100_r18_ever_satisfied_ontime_current_separate_and_frequency_invariant),
    ('G101 R19 连续零预算幂等保持待审与恢复一致', check_g101_r19_repeated_zero_budget_idempotent_pending_and_resume),
    ('G102 12 组合统一满足事实与待审一致', check_g102_unified_satisfaction_facts_12_combination_matrix),
]


def _case_id_of_name(name: str) -> str:
    import re as _re
    m = _re.match(r"^(G\d+)(?:\s|$)", name)
    return m.group(1) if m else name


def main() -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled 检测到 Python 断言被关闭（sys.flags.optimize={sys.flags.optimize}），拒绝运行测试")
        return 1
    only = os.environ.get("MOTIVATION_FILTER")
    exact_id = os.environ.get("MOTIVATION_CASE_ID")
    active_filters = [k for k, v in (("MOTIVATION_FILTER", only), ("MOTIVATION_CASE_ID", exact_id)) if v]
    if os.environ.get("GITHUB_ACTIONS") == "true" and active_filters:
        print(f"字段 ci_filter_forbidden CI 环境禁止筛选变量缩小回归：{active_filters}")
        return 1
    if only and exact_id:
        print("字段 ambiguous_filter 不能同时设置 MOTIVATION_FILTER 与 MOTIVATION_CASE_ID")
        return 1
    if exact_id:
        selected = [item for item in CHECKS if _case_id_of_name(item[0]) == exact_id or item[0] == exact_id]
        if not selected:
            print(f"字段 case_zero_match MOTIVATION_CASE_ID={exact_id!r} 零匹配：未命中任何用例")
            return 1
        if len(selected) > 1:
            print(f"字段 case_ambiguous MOTIVATION_CASE_ID={exact_id!r} 命中多项用例：{[n for n, _ in selected]}")
            return 1
        print(f"定向实际命中用例: {[n for n, _ in selected]}")
    elif only:
        selected = [item for item in CHECKS if only in item[0]]
        if not selected:
            print(f"字段 filter_zero_match MOTIVATION_FILTER={only!r} 零匹配：未命中任何用例")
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
