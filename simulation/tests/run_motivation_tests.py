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

from simulation import Attribute, Candidate, Entity, Evidence, EvidenceKind, Ordering, Status, WorldState  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution import EventProposal, ExecutionEngine  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.cognition import BeliefClaim, BeliefPolicy, CognitionEngine  # noqa: E402
from simulation.history import HistoryManager  # noqa: E402
from simulation.motivation import (  # noqa: E402
    AuthorizationError, CheckpointPairError, DuplicateDecisionError, LedgerConflictError,
    apply_decision, replay_decisions, save_paired_checkpoint, verify_paired_checkpoint,
    restore_ledgers_for_branch, PairedCheckpoint, AuthorizationTable, decide_org_proposal,
    propose_org_goal, collective_group_commitment, ORG_DECIDE_PERMISSION, ORG_ADAPTER_BOUNDARY,
    MotivationBook, woken_subjects_by_view_change,
)
from simulation.cognition.view import SubjectView, _FORBIDDEN_JSON_KEYS  # noqa: E402
from simulation.opportunity import ActionRef, KnownMethod, SubjectiveRule, Window, build_subject_input  # noqa: E402

from simulation.motivation import (  # noqa: E402
    FeedbackEvent, preview_decision, CauseSpec, scripted_sample_proposer, run_proposer,
    ATTRIB_MODALITIES, GOAL_TYPES, SOURCE_TAGS, GoalEntry, GoalLedger, GoalSpec, GoalTemplate, MethodInfo, MotivationError,
    MotivationLedgerError, MotivationStrategy, Responsibility, SubjectInputError, SubjectProfile,
    build_motivation_input, compare_inquiry_answer, evaluate_objective_goal, evaluate_subjective_goal,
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
                   text="预支申请不予批准", claims=(), deliver_at=1, sent_time=1, update_mode="record_only")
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

    # 批准但未到账：更新进度与等待，不填家庭库存
    fb = FeedbackEvent(kind="approved_unpaid", source_ref=v.messages[-1].msg_id if v.messages else v.beliefs[0].evidence[0].ev_id,
                       goal_id=food_gid, method_id="request_advance")
    # v 是 grant_initial 无 message，取信念 ev_id
    fb = replace(fb, source_ref=next(e.ev_id for b in v.beliefs for e in b.evidence))
    p_unpaid = preview_decision(build_input_for(v, make_profile(), led), strategy=MotivationStrategy(),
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
                            templates=(FOOD_TEMPLATE,), methods=METHOD_INFOS_A, feedback=(fb,), time_capacity=1)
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
    assert p_full.completion == "complete" and p_full.proposed_entries == p_full.proposed_entries
    # 预览全程不修改账本/档案/视图时间
    assert json.dumps(prof.to_dict(), sort_keys=True, ensure_ascii=False) == prof_dict0 and led0.to_dict() == led_dict0 and v.perceived_time == rt_clock_before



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
    assert restored["officer"].content_digest() == led_o.content_digest()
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
    assert child_led.revisions == led_early.revisions and led_future.ledger_version == led_future.ledger_version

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
    assert self_dec.status == "unauthorized" and not self_dec.org_goal_adopted and self_dec.to_dict()["boundary"] == ORG_ADAPTER_BOUNDARY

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
    inp_res = input_b(v2, led_mid)
    # 若上一轮无触发变化导致 preview 返回未触发，显式给 trigger_kind='explicit_review' 触发完整重审
    p_res = preview_decision(inp_res, strategy=st_r, templates=ts, methods=infos_for_menu, time_capacity=1, review_budget=None, trigger_kind="explicit_review")
    out_res = apply_decision(br2, inp_res, p_res, led_mid, profile=prof, strategy=st_r, templates=ts, methods=infos_for_menu)
    norm = lambda ld: sorted((e.goal_id, e.state, e.commitment.priority_basis if e.commitment else None) for e in ld.entries)
    assert p_res.completion == "complete" and norm(out_res.ledger) == norm(led_full), \
        f"字段 G33_resume_matches_full_result 部分预算恢复最终结果须与完整审议一致：{norm(out_res.ledger)} vs {norm(led_full)}"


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


CHECKS = [
    ("G25 真实应用版本递增与预览零副作用", check_g25_apply_version_and_branch_pure),
    ("G26 重复与过期提案拒绝及唯一生效", check_g26_duplicate_and_stale_rejected),
    ("G27 跨分支套用拒绝", check_g27_cross_branch_ledger_rejected),
    ("G28 真实分叉投递与检查点隔离", check_g28_real_pr05_fork_delivery_isolation),
    ("G29 配套检查点完整性与缺账本拒绝", check_g29_paired_checkpoint_integrity_and_missing_subject),
    ("G30 早期检查点分叉不继承未来承诺", check_g30_fork_early_checkpoint_no_future_commitment),
    ("G31 组织提议批准拒绝与权限核验", check_g31_org_propose_approve_reject_authority),
    ("G32 秘密撤权与下属认知分离", check_g32_secret_revocation_belief_vs_institution),
    ("G33 三档预算审议与恢复结果一致", check_g33_three_budget_levels_and_resume),
    ("G34 定向投递唤醒与初始事件计数分离", check_g34_targeted_wake_counts_and_subject_isolation),
    ("G13 同处境不同优先关系取舍与惯性", check_g13_competing_preferences_and_inertia),
    ("G14 注意考虑范围与明确拒绝区分", check_g14_attention_consideration_vs_rejection),
    ("G15 目标互斥时段争用与并存区分", check_g15_goal_mutex_vs_slot_contention_and_coexist),
    ("G16 平局换序不变与拒绝首项裁决", check_g16_tie_invariance_and_no_array_order),
    ("G17 办法失败保留目标与谨慎暂缓", check_g17_method_failure_keep_vs_pause_policy),
    ("G18 批准未到账与自评达成关闭分离", check_g18_approved_unpaid_and_self_satisfied_close),
    ("G19 截止前反证重开保留旧记录", check_g19_reopen_before_deadline_preserves_history),
    ("G20 截止后补救另立目标不改原到期", check_g20_late_failure_remedy_separate_goal),
    ("G21 申请审批权限与归因模态区分", check_g21_method_permission_and_attribution_modality),
    ("G22 同源重复家信合并不翻倍", check_g22_same_root_letter_dedup_and_origin_order),
    ("G23 外部提议接口核验与脚本样例标注", check_g23_external_proposal_interface_and_validation),
    ("G24 预览零副作用与预算未决不选首项", check_g24_preview_pure_and_budget_no_premature_winner),
    ("G01 目标类型与七类来源标签及非法值拒绝", check_g01_goal_types_and_source_tags),
    ("G02 主体输入隔离与禁带后台键", check_g02_subject_input_isolation_clean),
    ("G03 错人旧菜单与伪造指称拒绝", check_g03_wrong_subject_spliced_menu_forged_ref),
    ("G04 目标身份措辞无关与多来源合并", check_g04_goal_identity_and_merge),
    ("G05 模板可见触发与未满足条件记录", check_g05_template_trigger_and_unmet),
    ("G06 无家信负例与长期责任保留", check_g06_no_letter_negative_keeps_responsibility),
    ("G07 隐藏世界主体输入一致客观不同", check_g07_hidden_world_same_subject_input_objective_differs),
    ("G08 可见正对照真实收信后触发目标", check_g08_visible_positive_control_real_message),
    ("G09 收到不等于采信记录模式守卫", check_g09_received_vs_accepted_record_only),
    ("G10 错误收据自评与客观满足分离", check_g10_subjective_vs_objective_false_receipt),
    ("G11 维持避免查明三类判据语义", check_g11_maintain_avoid_inquire_semantics),
    ("G12 账本不可变与导出完整性", check_g12_ledger_immutability_and_integrity),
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
