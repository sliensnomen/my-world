#!/usr/bin/env python3
"""PR08 最小可运行中文示例：主体动力、归因与目标承诺时序表。

直接运行：python3 examples/motivation_demo.py
输出合法 JSON，含「中文时序表」「markdown时序表」「隐藏对照摘要」与可独立交给后续决策器的「主体侧输出」。
PR08 的目标形成/预览/采纳只改目标账本，不改库存、位置、权利或世界时钟，也不自动发送消息或提交事件。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from simulation import Attribute, Candidate, Entity, Evidence, EvidenceKind, Ordering, Status, WorldState  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.cognition import BeliefClaim  # noqa: E402
from simulation.history import HistoryManager  # noqa: E402
from simulation.opportunity import KnownMethod, Window, build_subject_input  # noqa: E402

from simulation.motivation import (  # noqa: E402
    FeedbackEvent, GoalTemplate, MethodInfo, MotivationStrategy, Responsibility, SubjectMotivationInput,
    SubjectProfile, apply_decision, build_motivation_input, evaluate_objective_goal, initial_ledger,
    preview_decision,
)

# 演示场景参数（只在示例脚本中给出；通用内核 simulation/motivation/ 不含任何场景人物或村名）
WINDOW_REQ = Window(1, 1, True, True, 1, "departure")
WINDOW_ROSTER = Window(1, 2, True, True, 1, "departure")
MI_REQ = MethodInfo("request_advance", "request_advance", WINDOW_REQ, 1, "superior", "递交预支薪粮申请")
MI_ROSTER = MethodInfo("check_roster", "check_roster", WINDOW_ROSTER, 1, "self", "核验名册")
KM = tuple(KnownMethod(m.action_type, m.label, m.window) for m in (MI_REQ, MI_ROSTER))

TPL_FOOD = GoalTemplate(
    "demo-food-template", 1, "achieve", "location", "family-home", "family_food", "drive",
    trigger_beliefs=(("family_food_short", "$responsibility_object", "yes"),),
    required_responsibility_tag="family_support", deadline_from="responsibility",
    object_override="food-parcel", method_ids=("request_advance",), intensity="high", fear_of_loss="家人明日开饭断粮")
TPL_ROSTER = GoalTemplate(
    "demo-roster-template", 1, "achieve", "roster_checked", "yes", "duty_roster", "role_institution",
    trigger_beliefs=(("roster_pending", "$self", "yes"),), required_responsibility_tag="roster_duty",
    deadline_from="responsibility", object_override="office", method_ids=("check_roster",), fear_of_loss="名册交接失职")


def demo_world(parcel_home=False):
    ev = Evidence(kind=EvidenceKind.EVENT, card_id="ev-init", rel="ev-init.md", digest="d", card_status="canon",
                  source_field="object", event_kind="move", when=1, when_sort=1, ordering=Ordering.WHEN_SORT)
    entities = {
        "officer": Entity("officer", "character", "officer", "card"),
        "superior": Entity("superior", "character", "superior", "card"),
        "neighbor": Entity("neighbor", "character", "neighbor", "card"),
        "office": Entity("office", "location", "office", "card"),
        "family-home": Entity("family-home", "location", "family-home", "card"),
        "food-parcel": Entity("food-parcel", "item", "food-parcel", "card"),
    }
    parcel_loc = "family-home" if parcel_home else "office"
    attrs = {
        ("location", "food-parcel"): Attribute("location", "food-parcel", (Candidate(parcel_loc, support=(ev,)),)),
        ("location", "officer"): Attribute("location", "officer", (Candidate("office", support=(ev,)),)),
    }
    return WorldState(root=Path("<demo-pr08>"), entities=entities, timeline=(), attributes=attrs,
                      existences={}, anomalies=(), unreadable=(), issues=())


def profile():
    return SubjectProfile(
        subject_id="officer", roles=("duty_officer",), responsibilities=(
            Responsibility("family_support", "家庭供养责任", "family", deadline=4, source_tag="relation_commitment", source_ref="charter:family"),
            Responsibility("roster_duty", "名册核验职责", "office", deadline=2, source_tag="role_institution", source_ref="charter:office"),
        ),
        bottom_lines=("不擅自动用公粮",), priority_order=("family_food", "duty_roster"),
        known_object_ids=("family", "office"), sources=(("role_institution", "charter:office"),), version=1)


def visible_materials(view):
    msgs = [f"T{m.received_time}收：{dict(m.content).get('text')}" for m in view.messages[-3:]]
    short_st = view.belief_status("family_food_short", "family", "yes").value
    parcel_belief = view.current_value("location", "food-parcel")
    return [*(msgs or ["（暂无新投递消息）"]), f"信以为家中缺粮状态={short_st}", f"本人以为包裹位置={parcel_belief}"]


def step_summary(now_label, view, prev, led, prof, objective_text, changed_note):
    responsibilities = [r.label for r in prof.responsibilities]
    food_entries = [e for e in led.entries if e.goal.axis == "location"]
    food_state = "；".join(f"{e.goal.goal_type}:{e.state}({e.end_reason or e.goal_id[:8]})" for e in food_entries) or "尚无口粮目标条目"
    subj_note = changed_note + f"｜账本口粮条目：{food_state}｜自评/进度：{[e.subjective_satisfied.value for e in food_entries]}"
    return {
        "时点": now_label,
        "本人可见材料": visible_materials(view),
        "主观解释": subj_note,
        "目标改变": changed_note,
        "保留的责任": responsibilities,
        "客观对照（仅研究者可见）": objective_text,
    }


def to_markdown(rows):
    cols = ("时点", "本人可见材料", "主观解释", "目标改变", "保留的责任", "客观对照（仅研究者可见）")
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for r in rows:
        cells = []
        for c in cols:
            v = r[c]
            txt = "；".join(v) if isinstance(v, list) else str(v)
            cells.append(txt.replace("|", "/").replace("\n", " "))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def run_demo() -> dict:
    prof = profile()
    st_keep = MotivationStrategy(failure_policy="keep_goal", inertia_on_tie=True)
    methods = (MI_REQ, MI_ROSTER)
    templates = (TPL_FOOD, TPL_ROSTER)

    mgr = HistoryManager(mode="research")
    rt = create_runtime(demo_world(parcel_home=False))
    rt.advance_clock(1)
    mgr.create_root(rt, history_id="demo-root", execution_rules=[CustodyTransferRule()])
    br = mgr.get("demo-root")
    br.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1, visible_origin="当值名册")
    led = initial_ledger("officer", str(br.history_id))
    rows = []

    # 1. T1 无家信
    v1 = br.cognition.view_for("officer")
    inp1 = build_motivation_input(v1, build_subject_input(v1, KM), prof, led, known_methods=KM)
    p1 = preview_decision(inp1, strategy=st_keep, templates=templates, methods=methods, time_capacity=1)
    led = apply_decision(br, inp1, p1, led, profile=prof, strategy=st_keep, templates=templates, methods=methods).ledger
    obj_goal = next((e.goal for e in led.entries if e.goal.axis == "location"), None)
    obj_txt_1 = "包裹位置仍在 office，未到 family-home"
    rows.append(step_summary("T1（未收家信）", v1, p1, led, prof, "客观包裹位置不在 family-home（仍在 office）",
                             "未生口粮目标；仅保留名册职责与家庭长期责任"))

    # 2. T1 收到并采信家信
    br.send_message(message_id="dm-letter", sender="neighbor", receiver="officer",
                    claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)],
                    deliver_at=1, sent_time=1, update_mode="accept", text="家中余粮只够今天",
                    visible_origin="家信出处")
    br.deliver_due()
    v2 = br.cognition.view_for("officer")
    inp2 = build_motivation_input(v2, build_subject_input(v2, KM), prof, led, known_methods=KM)
    p2 = preview_decision(inp2, strategy=st_keep, templates=templates, methods=methods, time_capacity=1)
    led = apply_decision(br, inp2, p2, led, profile=prof, strategy=st_keep, templates=templates, methods=methods).ledger
    food_e2 = next(e for e in led.entries if e.goal.axis == "location")
    obj_txt_2 = evaluate_objective_goal(food_e2.goal, br.runtime).objective_status.value
    next_m = p2.to_dict()["next_step_intention"]["method_id"] if p2.to_dict()["next_step_intention"] else None
    rows.append(step_summary("T1（收家信后）", v2, p2, led, prof,
                             f"客观口粮目标满足={obj_txt_2}（包裹仍在 office）；PR08 未自动发信或提交",
                             f"自主采纳口粮目标（优先依据 {food_e2.commitment.priority_basis}），申请窗口止 T1、审批权在 superior；"
                             f"名册目标保留（{[e.state for e in led.entries if e.goal.axis == 'roster_checked']}）；下一步提议={next_m}"))

    # 3. T1 预支申请遭拒（只阻办法，不放弃口粮目标，也不认定上级恶意）
    br.send_message(message_id="dm-reject", sender="superior", receiver="officer",
                    text="预支申请未获批准", claims=[BeliefClaim("method_outcome", "request_advance", "rejected", fact_time=1)],
                    deliver_at=1, sent_time=1, update_mode="record_only")
    br.deliver_due()
    v3 = br.cognition.view_for("officer")
    fb_rej = FeedbackEvent(kind="method_rejected", source_ref=v3.messages[-1].msg_id,
                           goal_id=food_e2.goal_id, method_id="request_advance")
    inp3 = build_motivation_input(v3, build_subject_input(v3, KM), prof, led, known_methods=KM)
    p3 = preview_decision(inp3, strategy=st_keep, templates=templates, methods=methods, feedback=(fb_rej,), time_capacity=1)
    led = apply_decision(br, inp3, p3, led, profile=prof, strategy=st_keep, templates=templates, methods=methods).ledger
    food_e3 = next(e for e in led.entries if e.goal.goal_id == food_e2.goal_id)
    rows.append(step_summary("T1（申请被拒）", v3, p3, led, prof,
                             f"客观口粮目标满足={evaluate_objective_goal(food_e3.goal, br.runtime).objective_status.value}（仍无粮到家）",
                             f"申请办法受阻（可用办法={list(food_e3.available_method_ids)}），口粮目标仍={food_e3.state}；未把拒信推成上级恶意"))

    # 4. T2 收到错误送粮收据（背景包裹仍在 office）：自评 True，客观 False
    br.send_message(message_id="dm-false-receipt", sender="neighbor", receiver="officer",
                    claims=[BeliefClaim("location", "food-parcel", "family-home", fact_time=2)],
                    deliver_at=2, sent_time=1, update_mode="accept", text="送粮收据（内容有误）",
                    visible_origin="收据出处")
    br.advance_clock(2)
    br.deliver_due()
    v4 = br.cognition.view_for("officer")
    inp4 = build_motivation_input(v4, build_subject_input(v4, KM), prof, led, known_methods=KM)
    p4 = preview_decision(inp4, strategy=st_keep, templates=templates, methods=methods, time_capacity=1)
    led = apply_decision(br, inp4, p4, led, profile=prof, strategy=st_keep, templates=templates, methods=methods).ledger
    food_e4 = next(e for e in led.entries if e.goal.goal_id == food_e2.goal_id)
    obj4 = evaluate_objective_goal(food_e4.goal, br.runtime)
    rows.append(step_summary("T2（收到有误收据）", v4, p4, led, prof,
                             f"客观状态={obj4.objective_status.value}（包裹实际仍在 office，未送达）",
                             f"本人自评达成={food_e4.subjective_satisfied.value}，条目关闭={food_e4.end_reason}、停止本轮追求（意愿 pursuing={food_e4.pursuing}）"))

    # 5. T3 收到更正消息（截止 deadline=4 之前）：重开同一目标，保留旧记录
    br.send_message(message_id="dm-correction", sender="neighbor", receiver="officer",
                    claims=[BeliefClaim("location", "food-parcel", "office", fact_time=3)],
                    deliver_at=3, sent_time=2, update_mode="correct", text="更正：包裹其实未送到",
                    visible_origin="更正出处")
    br.advance_clock(3)
    br.deliver_due()
    v5 = br.cognition.view_for("officer")
    fb_corr = FeedbackEvent(kind="correction_evidence", source_ref=v5.messages[-1].msg_id, goal_id=food_e2.goal_id)
    inp5 = build_motivation_input(v5, build_subject_input(v5, KM), prof, led, known_methods=KM)
    p5 = preview_decision(inp5, strategy=st_keep, templates=templates, methods=methods, feedback=(fb_corr,), time_capacity=1)
    prev_rev_count = len(led.revisions)
    led_final = apply_decision(br, inp5, p5, led, profile=prof, strategy=st_keep, templates=templates, methods=methods).ledger
    food_e5 = next(e for e in led_final.entries if e.goal.goal_id == food_e2.goal_id)
    obj5 = evaluate_objective_goal(food_e5.goal, br.runtime)
    rows.append(step_summary("T3（收到更正消息）", v5, p5, led_final, prof,
                             f"客观状态={obj5.objective_status.value}（与本人修正后自评一致）",
                             f"截止前反证重开同一目标 ID（entry_version {food_e4.entry_version}→{food_e5.entry_version}，state={food_e5.state}）；"
                             f"历史修订 {prev_rev_count}→{len(led_final.revisions)} 条只增不改"))

    # 隐藏邻居送粮对照（A1 vs A2）：只改后台包裹位置，不通知本人
    mgr_h1 = HistoryManager(mode="research")
    br_h1 = _hidden_pair_branch(mgr_h1, "demo-hidden-1", parcel_home=False)
    mgr_h2 = HistoryManager(mode="research")
    br_h2 = _hidden_pair_branch(mgr_h2, "demo-hidden-2", parcel_home=True)
    l_h1 = initial_ledger("officer", str(br_h1.history_id))
    l_h2 = initial_ledger("officer", str(br_h2.history_id))
    ih1 = build_motivation_input(br_h1.cognition.view_for("officer"), build_subject_input(br_h1.cognition.view_for("officer"), KM), prof, l_h1, known_methods=KM)
    ih2 = build_motivation_input(br_h2.cognition.view_for("officer"), build_subject_input(br_h2.cognition.view_for("officer"), KM), prof, l_h2, known_methods=KM)
    ph1 = preview_decision(ih1, strategy=st_keep, templates=templates, methods=methods, time_capacity=1)
    ph2 = preview_decision(ih2, strategy=st_keep, templates=templates, methods=methods, time_capacity=1)
    fg = next(e.goal for e in ph1.proposed_entries if e.goal.axis == "location")
    hidden_summary = {
        "主体输入一致": subject_without_digest(ih1) == subject_without_digest(ih2),
        "目标与承诺一致": [e.to_dict() for e in ph1.proposed_entries] == [e.to_dict() for e in ph2.proposed_entries],
        "客观状态_未告知未送粮": evaluate_objective_goal(fg, br_h1.runtime).objective_status.value,
        "客观状态_邻居已偷偷送粮": evaluate_objective_goal(fg, br_h2.runtime).objective_status.value,
    }

    subject_side = inp5.to_dict()
    return {
        "说明": "北堤粮署值守员示例（时点离散 T1/T2/T3）；最后一列客观对照只供研究者看，不进入主体输入。",
        "中文时序表": rows,
        "markdown时序表": to_markdown(rows),
        "隐藏对照摘要": hidden_summary,
        "主体侧输出": subject_side,
        "最终账本修订条数": len(led_final.revisions),
    }


def _hidden_pair_branch(mgr, bid, parcel_home):
    rt = create_runtime(demo_world(parcel_home=parcel_home))
    rt.advance_clock(1)
    mgr.create_root(rt, history_id=bid, execution_rules=[CustodyTransferRule()])
    br = mgr.get(bid)
    br.grant_initial("officer", [BeliefClaim("roster_pending", "officer", "yes", fact_time=1)], at_time=1, visible_origin="当值名册")
    br.send_message(message_id="dm-letter", sender="neighbor", receiver="officer",
                    claims=[BeliefClaim("family_food_short", "family", "yes", fact_time=1)],
                    deliver_at=1, sent_time=1, update_mode="accept", text="家中余粮只够今天", visible_origin="家信出处")
    br.deliver_due()
    return br


def subject_without_digest(inp):
    d = inp.to_dict()
    d.pop("ledger_digest", None)
    return d


def main() -> int:
    print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
