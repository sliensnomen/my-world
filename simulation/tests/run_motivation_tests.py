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
from simulation.cognition.view import SubjectView, _FORBIDDEN_JSON_KEYS  # noqa: E402
from simulation.opportunity import ActionRef, KnownMethod, SubjectiveRule, Window, build_subject_input  # noqa: E402

from simulation.motivation import (  # noqa: E402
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


CHECKS = [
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
