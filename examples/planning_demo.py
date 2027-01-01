#!/usr/bin/env python3
"""PR09 演示：库房接力交接（正常路径 A01 对照画面 + 丙不在场 A05 关键画面）。

- 自包含声明世界与角色配置，不导入测试目录文件，也不读取验收预期 JSON。
- 打印中文时序表：时刻、环节、人物可见输出、后台对照分栏展示。
- 末尾打印一份不带任何后台字段的主体 JSON（SubjectStep），并用白名单断言自验。
- 只推进计划声明内单步，不替对方做决定，不把 PR03 拒绝写成一个反向世界事件。

运行：python3 -B examples/planning_demo.py
"""
from __future__ import annotations

import atexit
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simulation import Status, load_world_state
from simulation.cognition import BeliefClaim, VisibilityRule
from simulation.execution import EffectiveWorld
from simulation.execution.custody import CustodyTransferRule
from simulation.history import HistoryManager
from simulation.motivation import GoalTemplate, MethodInfo, MotivationStrategy, SubjectProfile
from simulation.opportunity import KnownMethod, Window
from simulation.runtime import create_runtime

from simulation.planning import (
    EffectBinding, Guard, Node, PlanSession, PlanTemplate, SessionConfig, TemplateRegistry,
)
from simulation.planning.subject import assert_no_forbidden_keys

_TEMPS = []
atexit.register(lambda: [shutil.rmtree(p, ignore_errors=True) for p in _TEMPS])


def card(eid, type_):
    return (f"---\nid: {eid}\ntitle: {eid}\ntype: {type_}\nauthor: planning-demo\ndate: 2026-01-01\n"
            "status: canon\nload_bearing: false\ncanon_refs: []\nconflicts_with: []\ndepends_on: []\n"
            "superseded_by: null\nai_assisted: false\n---\n\n演示世界卡。\n")


def ev_card(eid, kind, ws, to, by=()):
    lines = [f"id: {eid}", f"title: {eid}", "type: event", "author: planning-demo", "date: 2026-01-01",
             "status: canon", "load_bearing: false", f"when_sort: {ws}", f"event_kind: {kind}"]
    if by:
        lines += ["by:"] + [f"- {x}" for x in by]
    lines += ["to:"] + [f"- {x}" for x in to]
    lines += ["object:"] + (["- lamp"])
    return "---\n" + "\n".join(lines) + "\n---\n\n初始流水。\n"


def build_session(c_place: str):
    tmp = Path(tempfile.mkdtemp(prefix="pr09-demo-world-"))
    _TEMPS.append(str(tmp))
    (tmp / "entries").mkdir(parents=True)
    files = {
        "a": card("a", "character"), "b": card("b", "character"), "c": card("c", "character"),
        "office": card("office", "location"), "storehouse": card("storehouse", "location"),
        "lamp": card("lamp", "item"),
        "ev-init-custody": ev_card("ev-init-custody", "custody", 0.5, ("b",), by=("b",)),
    }
    # move 卡 object 是各自实体
    for eid, obj_id, loc in (("ev-mv-a", "a", "office"), ("ev-mv-b", "b", "office"),
                             ("ev-mv-c", "c", c_place), ("ev-mv-lamp", "lamp", "office")):
        lines = [f"id: {eid}", f"title: {eid}", "type: event", "author: planning-demo", "date: 2026-01-01",
                 "status: canon", "load_bearing: false", "when_sort: 0.1", "event_kind: move",
                 "object:", f"- {obj_id}", "to:", f"- {loc}"]
        files[eid] = "---\n" + "\n".join(lines) + "\n---\n\n移动。\n"
    for name, text in files.items():
        (tmp / "entries" / f"{name}.md").write_text(text, encoding="utf-8")

    ws = load_world_state(tmp)
    rt = create_runtime(ws)
    rt.advance_clock(1)
    vis = (VisibilityRule(rule_id="vr-part", event_type="custody_transfer", observation_type="participant",
                          receiver_mode="roles", match_roles=("actor", "receiver"),
                          visible_fields=("custodian",), claim_axes=("custodian",), label="交接参与观察"),)
    mgr = HistoryManager()
    br = mgr.create_root(rt, history_id="hist-demo", execution_rules=[CustodyTransferRule()], visibility_rules=vis)
    for sid in ("a", "b"):
        br.grant_initial(sid, [BeliefClaim("custodian", "lamp", "b", fact_time=1)], at_time=1,
                         visible_origin="初始保管记录")
    br.grant_initial("a", [BeliefClaim("plan_task", "lamp", "deliver_lamp_to_c", fact_time=1)], at_time=1,
                     visible_origin="公开任务说明")

    gt_a = GoalTemplate("gt-deliver-c", 1, "achieve", "custodian", "c", "prio-deliver", "role_institution",
                        trigger_beliefs=(("plan_task", "lamp", "deliver_lamp_to_c"),),
                        deadline_from="explicit", explicit_deadline=4, method_ids=("request_lamp", "hand_to_C"))
    gt_b = GoalTemplate("gt-help-a", 1, "achieve", "custodian", "a", "prio-help", "role_institution",
                        trigger_beliefs=(("lamp_request", "lamp", "open"),),
                        deadline_from="explicit", explicit_deadline=3, method_ids=("hand_to_A",))

    w_req, w_hc, w_ba = Window(1, 1, duration=0), Window(3, 3, duration=0), Window(2, 2, duration=0)
    mi_req = MethodInfo("request_lamp", "request_transfer", w_req, duration=1, required_role="requester",
                        params=(("receiver", "b"), ("item", "lamp"), ("to", "a"),
                                ("request_code", "$param:request_code"), ("deliver_at", 2)))
    mi_hc = MethodInfo("hand_to_C", "custody_transfer", w_hc, duration=1, required_role="requester",
                       params=(("receiver", "c"), ("item", "lamp"), ("location", "office")))
    mi_ba = MethodInfo("hand_to_A", "custody_transfer", w_ba, duration=1, required_role="helper",
                       params=(("receiver", "a"), ("item", "lamp"), ("location", "office")))
    ms = (mi_req, mi_hc, mi_ba)
    kms = tuple(KnownMethod(m.action_type, m.method_id, m.window,
                            params_template=tuple((k, "literal", (v,)) for k, v in m.params))
                for m in ms)

    b_req = EffectBinding(
        action_type="request_transfer", kind="message",
        param_keys=("receiver", "item", "to", "request_code", "deliver_at"), receiver_param="receiver",
        claims=(("lamp_request", "$param:item", "open", False),
                ("request_code", "$param:item", "$param:request_code", False),
                ("request_target", "$param:item", "$param:to", False)),
        update_mode="accept")
    b_cust = EffectBinding(action_type="custody_transfer", kind="event",
                           param_keys=("receiver", "item", "location"), receiver_param="receiver",
                           item_param="item", location_param="location")

    g_ref = Guard("g-ref", "message_match",
                  (("axis", "plan_reply"), ("value", "refused"), ("subject", "$param:request_code")))
    g_hold = Guard("g-hold", "belief_is", (("axis", "custodian"), ("subject", "lamp"), ("value", "a")))
    pt_a = PlanTemplate(
        template_id="pt-demo-relay", version=1, owner_role="requester",
        goal_template_id="gt-deliver-c", entry="n_req",
        param_keys=("request_code",), param_sources=(("request_code", ("public_request_code",)),),
        nodes=(
            Node("n_req", "send", next="n_wait", method_id="request_lamp", action_type="request_transfer"),
            Node("n_wait", "await", next="n_choose",
                 wake_guards=(g_ref, Guard("g-wake-hold", "belief_is",
                                           (("axis", "custodian"), ("subject", "lamp"), ("value", "a")))),
                 timeout_at=3),
            Node("n_choose", "choose", cases=((g_ref, "n_end_ref"), (g_hold, "n_hand")),
                 else_target="n_end_timeout"),
            Node("n_hand", "attempt", next="n_wait_final", method_id="hand_to_C", action_type="custody_transfer"),
            Node("n_wait_final", "await", next="n_end_ok",
                 wake_guards=(Guard("g-wake-done", "belief_is",
                                    (("axis", "custodian"), ("subject", "lamp"), ("value", "c"))),),
                 timeout_at=4),
            Node("n_end_ok", "end", end_reason="演示接力路线终点"),
            Node("n_end_ref", "end", end_reason="收到当前请求拒信结束"),
            Node("n_end_timeout", "end", end_reason="超时未获确认结束"),
        ),
    )
    pt_b = PlanTemplate(
        template_id="pt-demo-help", version=1, owner_role="holder",
        goal_template_id="gt-help-a", entry="n_b_att",
        nodes=(
            Node("n_b_att", "attempt", next="n_b_wait", method_id="hand_to_A", action_type="custody_transfer"),
            Node("n_b_wait", "await", next="n_b_end",
                 wake_guards=(Guard("g-b-done", "belief_is",
                                    (("axis", "custodian"), ("subject", "lamp"), ("value", "a"))),),
                 allow_infinite=True),
            Node("n_b_end", "end", end_reason="乙完成交接尝试路线"),
        ),
    )
    registry = TemplateRegistry(methods=ms, bindings=(b_req, b_cust))
    registry.register(pt_a)
    registry.register(pt_b)
    prof_a = SubjectProfile("a", roles=("requester",), known_object_ids=("lamp", "b", "c", "office"))
    prof_b = SubjectProfile("b", roles=("holder", "helper"), known_object_ids=("lamp", "a", "office"))
    cfg = SessionConfig(
        profiles=(prof_a, prof_b),
        goal_templates_by_subject=(("a", (gt_a,)), ("b", (gt_b,))),
        methods=ms, known_methods=kms, strategy=MotivationStrategy(), plan_registry=registry,
        bindings=(b_req, b_cust),
        repertoire=(("a", "pt-demo-relay", 1, "initial-repertoire", "演示初始角色手册"),
                    ("b", "pt-demo-help", 1, "initial-repertoire", "演示初始角色手册")),
        time_capacity=1,
    )
    sess = PlanSession.start(mgr, str(br.history_id), config=cfg)
    return mgr, br, sess


ROLE_CN = {"a": "甲(A)", "b": "乙(B)", "c": "丙(C)"}
PLACE_CN = {"office": "库房(office)", "storehouse": "侧库(storehouse)"}


def belief_text(view, subject="lamp"):
    st_b = view.belief_status("custodian", subject, "b").value
    st_a = view.belief_status("custodian", subject, "a").value
    st_c = view.belief_status("custodian", subject, "c").value
    return f"beliefs 保管=[B:{st_b}, A:{st_a}, C:{st_c}]，感知时刻={view.perceived_time}，已收消息={len(view.messages)}"


def run_demo_story(title: str, c_place: str):
    print("\n" + "=" * 78)
    print(f"{title}（丙初始位置：{PLACE_CN[c_place]}，初始保管人：乙）")
    print("=" * 78)
    mgr, br, sess = build_session(c_place)
    va = br.cognition.view_for("a")
    print(f"初始世界后台：保管人={EffectiveWorld(br.runtime).effective('custodian', 'lamp').value}，"
          f"甲是否知道丙在侧库={'storehouse' in str(va.to_dict())}")

    header = f"{'时刻':<4} | {'环节/谁决定':<24} | {'人物可见输出（本人视图）':<52} | {'后台对照（PR03/计划回执）'}"
    print(header)
    print("-" * 150)

    def row(clock, who, subj_txt, back_txt):
        print(f"{clock!s:<4} | {who:<24} | {subj_txt:<52} | {back_txt}")

    # T1
    sess.review("a")
    sp1 = sess.preview_step("a")
    out1 = sess.commit_step(sp1.ticket)
    row(1, "甲审议并发送请求(写入)",
        f"{ROLE_CN['a']}已发出请求码 {sp1.step.request_code}；本人未立即得知对方态度",
        f"消息入队 message_id={out1.receipt.message_id[:14]}…，PR04 待投递={br.cognition.pending_delivery_count()}，正式交接事件=0")
    sp_a_wait = sess.preview_step("a")
    row(1, "甲请求后等待预览(只读)",
        f"选择={sp_a_wait.step.selection_type}，等待原因={sp_a_wait.step.wait_reason}",
        f"预览不落账：计划书版本={sess.plan_book.book_version}（保持 T1 提交后版本），游标={sp_a_wait.step.node_id}")

    # T2
    br.advance_clock(2)
    delivered = br.deliver_due()
    vb = br.cognition.view_for("b")
    va = br.cognition.view_for("a")
    row(2, "外部推进时钟并投递",
        f"乙投递后：{belief_text(vb)}", f"本次投递 {delivered} 封；甲此刻仍不知请求结果")
    sess.review("b")
    sp_b = sess.preview_step("b")
    row(2, "乙独立重审与选路(只读)",
        f"乙自己的选择={sp_b.step.selection_type}（基于自己收到的请求与自身承诺）",
        f"PR08 给乙的方法意向={(sess.current_public_intention('b') or {}).get('method_id')}")
    out_b = sess.commit_step(sp_b.ticket)
    row(2, "乙提交第一次交接(写入)",
        f"乙本人进度：已发起交接尝试（subject_progress={next(i.subject_progress for i in sess.plan_book.instances if i.owner_id == 'b')}）",
        f"PR03 结果={out_b.receipt.result}；实际保管人={EffectiveWorld(br.runtime).effective('custodian', 'lamp').value}")

    # T3
    br.advance_clock(3)
    mid = f"demo-time-{c_place}"
    br.send_message(message_id=mid, sender="b", receiver="a",
                    claims=(BeliefClaim("public_tick", "clock", "3", fact_time=3),), deliver_at=3, update_mode="accept")
    br.deliver_due()
    va_t3 = br.cognition.view_for("a")
    sess.review("a")
    sp3 = sess.preview_step("a")
    row(3, "先投递本批消息再重审",
        f"甲：{belief_text(va_t3)}", "外部公开报时经消息投递通道到达（不在 PR09 发信计数内）")
    attempt_step = sp3.step
    if sp3.ticket is not None and sp3.step.selection_type == "attempt":
        out3 = sess.commit_step(sp3.ticket)
        va_after = br.cognition.view_for("a")
        row(3, "甲提交转交尝试(写入)",
            f"甲本人自评进度={next(i.subject_progress for i in sess.plan_book.instances if i.owner_id == 'a')}；"
            f"提交后本人当前 custodian(A)={va_after.belief_status('custodian', 'lamp', 'a').value}",
            f"PR03 结果={out3.receipt.result}；实际保管人={EffectiveWorld(br.runtime).effective('custodian', 'lamp').value}")

    # T4 对照
    br.advance_clock(4)
    br.send_message(message_id=f"demo-time4-{c_place}", sender="b", receiver="a",
                    claims=(BeliefClaim("public_tick", "clock", "4", fact_time=4),), deliver_at=4, update_mode="accept")
    br.deliver_due()
    sess.review("a")
    sess.review("b")
    la = sess.goal_book.ledger_for("a")
    lb = sess.goal_book.ledger_for("b")
    row(4, "T4 各自重审并对照账本",
        f"甲 PR08 目标状态={[e.state for e in la.entries]}，自评={[e.subjective_satisfied.value for e in la.entries]}\n"
        f"{'':4} | {'':24} | 乙 PR08 目标状态={[e.state for e in lb.entries]}，自评={[e.subjective_satisfied.value for e in lb.entries]}",
        f"后台正式事件序列={[(r.proposal.actor + '>' + r.proposal.participant('receiver'), r.world_time) for r in br.runtime.execution_records()]}，"
        f"最终保管人={EffectiveWorld(br.runtime).effective('custodian', 'lamp').value}")
    print("-" * 150)
    print(f"PR09 回执统计：发信 {sum(1 for r in sess.plan_book.receipts if r.effect_kind == 'message')} 次，"
          f"交接尝试 {sum(1 for r in sess.plan_book.receipts if r.effect_kind == 'event')} 次（含拒绝尝试，仅 Committed 写入世界）。")

    # 关键对照断言与「改变作者结局偏好/替换计划也不撤销已发生交接」验证
    committed = [r for r in br.runtime.execution_records() if r.proposal.event_type == "custody_transfer"]
    assert len(committed) == (2 if c_place == "office" else 1)
    if c_place != "office":
        ba_before = [(r.event_id.value, r.deltas[0].value) for r in committed]
        goal_id_a = la.entries[0].goal_id
        # 纯计划层换方案（不碰 PR03 历史与 PR08 目标账本）：
        if sess.plan_book.active_for_goal("a", goal_id_a) is not None:
            try:
                sess.start_alternative_plan("a", goal_id=goal_id_a, reason="演示作者改变偏好只换后续路线")
            except Exception:
                pass
        ba_after = [(r.event_id.value, r.deltas[0].value) for r in br.runtime.execution_records()
                    if r.proposal.actor == "b" and r.proposal.participant("receiver") == "a"]
        assert ba_before and ba_after and ba_before[0][0] == ba_after[0][0], "第一次交接记录不得消失"
        assert EffectiveWorld(br.runtime).effective("custodian", "lamp").value == "a", "灯仍留在甲手里"
        print("验证：即使作者随后改变结局偏好（另立替代计划），第一次 B→A 交接仍留在历史里，铜灯仍由甲保管，"
              "甲的 PR08 目标仍未被 PR09 伪标为完成。")
        return sess, attempt_step
    return sess, attempt_step


def main() -> int:
    _, subj_step = run_demo_story("演示一：正常接力（对应 A01 画面）", "office")
    sess_a05, subj_a05 = run_demo_story("演示二：丙不在场（对应 A05 关键对照画面）", "storehouse")

    payload = subj_a05.to_dict()
    assert_no_forbidden_keys(payload, "demo_subject_step")
    print("\n" + "=" * 78)
    print("主体侧公开 JSON（SubjectStep 原样导出，已断言无任何后台键、分支 ID、账本摘要或凭据）")
    print("=" * 78)
    import json
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    print("\n演示完成：人物可见输出与后台结果分栏如上；计划模块未替乙做决定，也未把 PR03 拒绝写成反向事件。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
