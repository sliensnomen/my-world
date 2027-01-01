#!/usr/bin/env python3
"""PR10 有界自主运行与事件调度中文演示（自包含世界与模板，不导入测试目录，不读取验收 JSON）。

三项能力画面：
1. 自主推进：启动一次 run_until(4)，内核自行决定谁醒来、何时投递、何时交接；逐条打印唤醒依据与动作回执。
2. 改变未来：T1 稳定边界保存配套包并精确分叉，子支把请求投递改到 T4，子支错过交接窗口；父支与兄弟支照常交接。
3. 家用机运行：用 0/1/3 交替小预算分多次继续；budget=0 暂停世界时钟零增量，最终业务结果与一次跑完一致。

运行：python3 -B examples/scheduling_demo.py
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

from simulation import load_world_state
from simulation.cognition import BeliefClaim, VisibilityRule
from simulation.execution import EffectiveWorld
from simulation.execution.custody import CustodyTransferRule
from simulation.history import HistoryManager
from simulation.motivation import GoalTemplate, MethodInfo, MotivationStrategy, SubjectProfile
from simulation.opportunity import KnownMethod, Window
from simulation.planning import EffectBinding, Guard, Node, PlanTemplate, SessionConfig, TemplateRegistry
from simulation.runtime import create_runtime
from simulation.scheduling import ExternalInput, RunnerConfig, WorldRunner, restore_runner

_TEMPS = []
atexit.register(lambda: [shutil.rmtree(p, ignore_errors=True) for p in _TEMPS])


def _card(eid, type_):
    return (f"---\nid: {eid}\ntitle: {eid}\ntype: {type_}\nauthor: scheduling-demo\ndate: 2026-01-01\n"
            "status: canon\nload_bearing: false\ncanon_refs: []\nconflicts_with: []\ndepends_on: []\n"
            "superseded_by: null\nai_assisted: false\n---\n\n演示世界卡。\n")


def build_env(*, history_id="hist-pr10-demo"):
    tmp = Path(tempfile.mkdtemp(prefix="pr10-demo-world-"))
    _TEMPS.append(str(tmp))
    (tmp / "entries").mkdir(parents=True)
    files = {
        "a": _card("a", "character"), "b": _card("b", "character"), "c": _card("c", "character"),
        "office": _card("office", "location"), "storehouse": _card("storehouse", "location"),
        "lamp": _card("lamp", "item"),
        "ev-init-custody": (
            "---\nid: ev-init-custody\ntitle: ev-init-custody\ntype: event\nauthor: scheduling-demo\n"
            "date: 2026-01-01\nstatus: canon\nload_bearing: false\nwhen_sort: 0.5\nevent_kind: custody\n"
            "by:\n- b\nto:\n- b\nobject:\n- lamp\n---\n\n初始保管。\n"),
    }
    for eid, obj_id, loc in (("ev-mv-a", "a", "office"), ("ev-mv-b", "b", "office"),
                             ("ev-mv-c", "c", "office"), ("ev-mv-lamp", "lamp", "office")):
        files[eid] = (
            f"---\nid: {eid}\ntitle: {eid}\ntype: event\nauthor: scheduling-demo\ndate: 2026-01-01\n"
            f"status: canon\nload_bearing: false\nwhen_sort: 0.1\nevent_kind: move\nobject:\n- {obj_id}\nto:\n- {loc}\n"
            "---\n\n移动。\n")
    for name, text in files.items():
        (tmp / "entries" / f"{name}.md").write_text(text, encoding="utf-8")

    rt = create_runtime(load_world_state(tmp))
    rt.advance_clock(1)
    vis = (VisibilityRule(rule_id="vr-part", event_type="custody_transfer", observation_type="participant",
                          receiver_mode="roles", match_roles=("actor", "receiver"),
                          visible_fields=("custodian",), claim_axes=("custodian",), label="交接参与观察"),)
    mgr = HistoryManager()
    br = mgr.create_root(rt, history_id=history_id, execution_rules=[CustodyTransferRule()], visibility_rules=vis)
    for sid in ("a", "b"):
        br.grant_initial(sid, [BeliefClaim("custodian", "lamp", "b", fact_time=1)], at_time=1, visible_origin="初始保管记录")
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
                            params_template=tuple((k, "literal", (v,)) for k, v in m.params)) for m in ms)
    b_req = EffectBinding(
        action_type="request_transfer", kind="message",
        param_keys=("receiver", "item", "to", "request_code", "deliver_at"), receiver_param="receiver",
        claims=(("lamp_request", "$param:item", "open", False),
                ("request_code", "$param:item", "$param:request_code", False),
                ("request_target", "$param:item", "$param:to", False)), update_mode="accept")
    b_cust = EffectBinding(action_type="custody_transfer", kind="event",
                           param_keys=("receiver", "item", "location"), receiver_param="receiver",
                           item_param="item", location_param="location")
    g_ref = Guard("g-ref", "message_match", (("axis", "plan_reply"), ("value", "refused"), ("subject", "$param:request_code")))
    g_hold = Guard("g-hold", "belief_is", (("axis", "custodian"), ("subject", "lamp"), ("value", "a")))
    pt_a = PlanTemplate(
        template_id="pt-demo-relay", version=1, owner_role="requester", goal_template_id="gt-deliver-c", entry="n_req",
        param_keys=("request_code",), param_sources=(("request_code", ("public_request_code",)),),
        nodes=(
            Node("n_req", "send", next="n_wait", method_id="request_lamp", action_type="request_transfer"),
            Node("n_wait", "await", next="n_choose",
                 wake_guards=(g_ref, g_hold), timeout_at=3),
            Node("n_choose", "choose", cases=((g_ref, "n_end_ref"), (g_hold, "n_hand")), else_target="n_end_timeout"),
            Node("n_hand", "attempt", next="n_wait_final", method_id="hand_to_C", action_type="custody_transfer"),
            Node("n_wait_final", "await", next="n_end_ok",
                 wake_guards=(Guard("g-wake-done", "belief_is",
                                    (("axis", "custodian"), ("subject", "lamp"), ("value", "c"))),), timeout_at=4),
            Node("n_end_ok", "end", end_reason="接力路线完成"),
            Node("n_end_ref", "end", end_reason="收到拒信结束"),
            Node("n_end_timeout", "end", end_reason="超时未确认结束"),
        ))
    pt_b = PlanTemplate(
        template_id="pt-demo-help", version=1, owner_role="holder", goal_template_id="gt-help-a", entry="n_b_att",
        nodes=(
            Node("n_b_att", "attempt", next="n_b_wait", method_id="hand_to_A", action_type="custody_transfer"),
            Node("n_b_wait", "await", next="n_b_end",
                 wake_guards=(Guard("g-b-done", "belief_is", (("axis", "custodian"), ("subject", "lamp"), ("value", "a"))),),
                 allow_infinite=True),
            Node("n_b_end", "end", end_reason="协助交接路线结束"),
        ))
    registry = TemplateRegistry(methods=ms, bindings=(b_req, b_cust))
    registry.register(pt_a)
    registry.register(pt_b)
    scfg = SessionConfig(
        profiles=(SubjectProfile("a", roles=("requester",), known_object_ids=("lamp", "b", "c", "office")),
                  SubjectProfile("b", roles=("holder", "helper"), known_object_ids=("lamp", "a", "office"))),
        goal_templates_by_subject=(("a", (gt_a,)), ("b", (gt_b,))), methods=ms, known_methods=kms,
        strategy=MotivationStrategy(), plan_registry=registry, bindings=(b_req, b_cust),
        repertoire=(("a", "pt-demo-relay", 1, "initial-repertoire", "角色手册"),
                    ("b", "pt-demo-help", 1, "initial-repertoire", "角色手册")), time_capacity=1)
    rcfg = RunnerConfig(session_config=scfg, seats=("a", "b"))
    schedule = (ExternalInput.time_signal("demo-sig-t3", 3, ("a",)),
                ExternalInput.time_signal("demo-sig-t4", 4, ("a", "b")))
    return mgr, br, rcfg, schedule


NAME_CN = {"a": "甲(A)", "b": "乙(B)", "c": "丙(C)"}


def summary_line(br, session):
    cust = EffectiveWorld(br.runtime).effective("custodian", "lamp").value
    exec_pairs = [(rec.proposal.actor, rec.proposal.participant("receiver"))
                  for rec in br.runtime.execution_records()]
    return f"保管人={NAME_CN.get(cust, cust)}，正式交接事件={exec_pairs}"


def main() -> int:
    print("=" * 78)
    print("演示一：自主推进（作者只调用一次 run_until(4)，不指定谁何时行动）")
    print("=" * 78)
    mgr, br, rcfg, sched = build_env(history_id="hist-demo-autonomous")
    r = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=sched)
    rep = r.run_until(4, budget=1000)
    print(f"停机报告：stop_reason={rep.stop_reason} now={rep.now} next_due={rep.next_due} work_used={rep.work_used}")
    print("时刻 | 同刻轮 | 主体 | 唤醒依据(refs) | 感知时刻 | 选路 | 回执类型/结果")
    for t in rep.researcher["turns"]:
        print(f"{t['clock_now']}    | {t['round_no']}      | {NAME_CN.get(t['subject_id'])} | "
              f"{','.join(t['wake_basis']['refs'])} | {t['perceived_time']} | "
              f"{t['selection_type']}{('/' + t['end_reason']) if t['end_reason'] else ''} | "
              f"{t['receipt_kind']}/{t['receipt_result'] or '-'}")
    cust1 = EffectiveWorld(br.runtime).effective("custodian", "lamp").value
    print("业务终局：" + summary_line(br, r.session))
    assert cust1 == "c" and rep.now == 4

    print("\n" + "=" * 78)
    print("演示二：改变未来（T1 稳定边界保存并分叉，子支把请求投递改到 T4）")
    print("=" * 78)
    mgr2, br2, rcfg2, sched2 = build_env(history_id="hist-demo-parent")
    r_parent = WorldRunner.start(mgr2, str(br2.history_id), config=rcfg2, schedule=sched2)
    r_parent.run_until(1, budget=500)
    bnd = r_parent.save_runner_checkpoint()
    child_late = mgr2.fork(str(br2.history_id), at_checkpoint_id=bnd.world_checkpoint_id, history_id="hist-demo-child-late")
    child_keep = mgr2.fork(str(br2.history_id), at_checkpoint_id=bnd.world_checkpoint_id, history_id="hist-demo-child-keep")
    rc_late = restore_runner(mgr2, child_late, bnd)
    rc_keep = restore_runner(mgr2, child_keep, bnd)
    dids = sorted(d.delivery_id for d in child_late.cognition.deliveries(status="pending") if d.receiver == "b")
    assert len(dids) == 1
    rc_late.enqueue(ExternalInput.reschedule("demo-child-delay", 2, dids[0], 4))
    rc_late.run_until(4, budget=1000)
    r_parent.run_until(4, budget=1000)
    rc_keep.run_until(4, budget=1000)
    print(f"父支（原驱动继续）：{summary_line(br2, r_parent.session)}")
    print(f"兄弟支（未改期）：  {summary_line(child_keep, rc_keep.session)}")
    print(f"子支（改期到 T4）： {summary_line(child_late, rc_late.session)}")
    assert EffectiveWorld(br2.runtime).effective("custodian", "lamp").value == "c"
    assert EffectiveWorld(child_keep.runtime).effective("custodian", "lamp").value == "c"
    assert EffectiveWorld(child_late.runtime).effective("custodian", "lamp").value == "b"

    print("\n" + "=" * 78)
    print("演示三：家用机运行（0/1/3 交替小预算分多次继续，暂停不偷走世界时间）")
    print("=" * 78)
    mgr3, br3, rcfg3, sched3 = build_env(history_id="hist-demo-sliced")
    r3 = WorldRunner.start(mgr3, str(br3.history_id), config=rcfg3, schedule=sched3)
    budgets = (0, 1, 3)
    print("调用序 | 给定预算 | 停机原因 | 时钟前→时钟后 | 本次工作单位数")
    for i in range(200):
        b = budgets[i % 3]
        before_t = br3.runtime.clock().now
        rp = r3.run_until(4, budget=b)
        after_t = br3.runtime.clock().now
        if i < 14:
            print(f"{i + 1:>5} | {b:>8} | {rp.stop_reason} | {before_t} → {after_t} | {rp.work_used}")
        if b == 0:
            assert before_t == after_t and rp.work_used == 0
        if after_t == 4 and rp.stop_reason in ("horizon_reached", "quiescent") and rp.work_used == 0:
            break
    print("分段终局：" + summary_line(br3, r3.session))
    assert EffectiveWorld(br3.runtime).effective("custodian", "lamp").value == "c"
    print("\n三项演示全部自验通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
