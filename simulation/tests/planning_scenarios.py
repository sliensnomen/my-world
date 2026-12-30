"""PR09 实验 A 场景驱动（测试侧）：用独立声明的环境差异驱动真实会话与分支，不读取 expected。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.cognition import BeliefClaim
from simulation.execution import EffectiveWorld

import planning_fixture as fx
from simulation.planning import PendingReconciliationError, PlanSession

# 每个用例只声明环境/输入差异（policy、初始隐藏位置、可见性规则、投递改期、外部信号、预算与故障注入点）。
CASE_ENV_SPECS = {
    "A01": dict(b_policy="cooperate", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=False),
    "A02": dict(b_policy="refuse", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=False),
    "A03": dict(b_policy="silent", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=False),
    "A04": dict(b_policy="cooperate", c_place="office", visibility="participants", delay_request_to=4,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=False),
    "A05": dict(b_policy="cooperate", c_place="storehouse", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=False),
    "A06": dict(b_policy="cooperate", c_place="office", visibility="actor_only", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=False),
    "A07": dict(b_policy="silent", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=True, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=False),
    "A08": dict(b_policy="silent", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=True, replay_n=0, fault=None, zero_step_first=False),
    "A09": dict(b_policy="cooperate", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=2, fault=None, zero_step_first=False),
    "A10": dict(b_policy="cooperate", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault="sync_after_execute_before_observe",
                zero_step_first=False),
    "A11": dict(b_policy="cooperate", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault="send_after_enqueue_raise",
                zero_step_first=False),
    "A12": dict(b_policy="cooperate", c_place="office", visibility="participants", delay_request_to=None,
                wrong_receipt=False, conflict_evidence=False, replay_n=0, fault=None, zero_step_first=True),
}

MSG_LABEL = {"request_transfer": "request", "decline_transfer": "refusal"}


@dataclass
class ScenarioResult:
    case_id: str
    manager: object
    branch: object
    session: object
    oracle: dict
    trace: list
    notes: dict


def _short(s, n=10):
    return s[:n] if isinstance(s, str) else s


def compute_oracle(session, branch, base_exec_count=0):
    receipts = list(session.plan_book.receipts)
    msg_receipts = [r for r in receipts if r.effect_kind == "message"]
    messages = [MSG_LABEL.get(r.action["action_type"], r.action["action_type"]) for r in msg_receipts]

    # 交叉核验：每个消息回执对应唯一真实消息信封，且不重复计数
    all_msgs = {m.message_id: m for m in branch.cognition.messages()}
    msg_ids = [r.message_id for r in msg_receipts]
    assert len(set(msg_ids)) == len(msg_ids), "同一消息 ID 出现多张非重放回执"
    for mid in msg_ids:
        assert mid in all_msgs, f"回执消息 {mid} 不在 PR04 消息表"

    attempts = []
    committed_event_ids_from_receipts = []
    for r in receipts:
        if r.effect_kind != "event":
            continue
        params = dict(r.action["params"])
        actor_lbl = fx.role_label(r.action["actor"])
        recv_lbl = fx.role_label(params["receiver"])
        attempts.append(f"{actor_lbl}>{recv_lbl}:{r.result}")
        if r.result == "Committed":
            committed_event_ids_from_receipts.append(r.event_id)

    exec_records = list(branch.runtime.execution_records())[base_exec_count:]
    for rec in exec_records:
        assert rec.proposal.event_type == "custody_transfer", f"意外非交接正式事件 {rec.proposal.event_type}"
    commits = []
    for rec in exec_records:
        commits.append(f"{fx.role_label(rec.proposal.actor)}>{fx.role_label(rec.proposal.participant('receiver'))}")
    assert set(committed_event_ids_from_receipts) == {rec.event_id.value for rec in exec_records}, \
        "Committed 回执与 runtime 正式执行账本事件集合不一致"

    final_c = fx.role_label(EffectiveWorld(branch.runtime).effective("custodian", "lamp").value)
    return {"messages": messages, "attempts": attempts, "commits": commits, "final_custodian": final_c}


def run_a_case(case_id: str) -> ScenarioResult:
    spec = CASE_ENV_SPECS[case_id]
    mgr, br, _ = fx.make_lamp_world(c_place=spec["c_place"], visibility_mode=spec["visibility"],
                                    history_id=f"hist-{case_id.lower()}-a")
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config(spec["b_policy"]))
    trace = []
    notes = {}

    def tlog(tag, who, subj_info, backend_info=None):
        trace.append({"t_clock": br.runtime.clock().now, "tag": tag, "who": who,
                      "subject": subj_info, "backend": backend_info or {}})

    # T1 甲审议并发送请求
    sess.review("a")
    sp_req = sess.preview_step("a")
    req_ticket = sp_req.ticket

    if spec["fault"] == "send_after_enqueue_raise":
        orig_send = br.send_message
        state = {"calls": 0}

        def send_then_raise(**kw):
            state["calls"] += 1
            out = orig_send(**kw)
            br.send_message = orig_send
            raise RuntimeError("injected-after-send-enqueue")
        br.send_message = send_then_raise
        try:
            sess.commit_step(req_ticket)
        except PendingReconciliationError as e:
            notes["a11_fault"] = {"raised": type(e).__name__, "str": str(e),
                                  "envelope_count_after_fault": len(br.cognition.messages()),
                                  "pending_delivery": br.cognition.pending_delivery_count(),
                                  "plan_cursor_after_fault": sess.plan_book.instances[0].node_id if sess.plan_book.instances else None,
                                  "receipts_after_fault": len(sess.plan_book.receipts),
                                  "outer_caller_got_return": False}
            tlog("A11 注入异常：入队已发生但调用方拿到异常", "a", {"envelopes": len(br.cognition.messages())},
                 {"receipts": len(sess.plan_book.receipts), "write_blocked": sess.has_pending_reconciliation})
        else:
            raise AssertionError("A11 注入点未触发 PendingReconciliationError")
        finally:
            br.send_message = orig_send
        rec1 = sess.reconcile()
        notes["a11_reconcile_1"] = dict(rec1)
        rec2 = sess.reconcile()
        notes["a11_reconcile_2"] = dict(rec2)
        notes["a11_envelopes_after_recovery"] = len(br.cognition.messages())
    else:
        out_req = sess.commit_step(req_ticket)
        tlog("T1 甲提交请求", "a", {"selection": sp_req.step.selection_type},
             {"outcome": out_req.outcome, "receipts": len(sess.plan_book.receipts),
              "exec_world": br.runtime.execution_count()})

    # A09 原票重交（同票重交多次，内容相同只返回原回执且 replayed 标记）
    replay_outs = []
    for k in range(spec["replay_n"]):
        out_r = sess.commit_step(req_ticket)
        replay_outs.append({"replayed": out_r.replayed, "executed": out_r.executed, "outcome": out_r.outcome})
    if spec["replay_n"]:
        notes["a09_replays"] = replay_outs
        notes["a09_msgs_after_replays"] = len(br.cognition.messages())

    # 外部改期（A04：用 PR04 reschedule_delivery 将请求投递改到 T4）
    req_mid = next(r.message_id for r in sess.plan_book.receipts if r.effect_kind == "message")
    if spec["delay_request_to"] is not None:
        dids = [d.delivery_id for d in br.cognition.deliveries()
                if d.message_id == req_mid and d.status == "pending"]
        assert len(dids) == 1
        br.cognition.reschedule_delivery(dids[0], spec["delay_request_to"])
        notes["rescheduled_delivery_to"] = spec["delay_request_to"]

    # T2 外部推进时钟并投递本批到期消息
    br.advance_clock(2)
    delivered_t2 = br.deliver_due()
    vb_t2 = br.cognition.view_for("b")
    notes["b_received_before_delivery_t1"] = notes.get("b_received_before_delivery_t1")
    tlog("T2 外部投递到期消息", "external", {"delivered": delivered_t2},
         {"b_has_request_belief": vb_t2.belief_status("lamp_request", "lamp", "open").value})

    # T2 乙独立重审与选路
    rb = sess.review("b")
    sp_b = sess.preview_step("b")
    notes["b_t2"] = {"intention": (rb.preview.next_step_intention or {}).get("method_id"),
                     "selection_type": sp_b.step.selection_type, "wait_reason": sp_b.step.wait_reason,
                     "has_ticket": sp_b.ticket is not None,
                     "b_msgs_count": len(vb_t2.messages)}
    if sp_b.ticket is not None:
        if spec["fault"] == "sync_after_execute_before_observe":
            orig_sync = br.sync_cognition

            def sync_fail_once():
                br.sync_cognition = orig_sync
                raise RuntimeError("injected-before-sync-observation")
            br.sync_cognition = sync_fail_once
            try:
                sess.commit_step(sp_b.ticket)
            except PendingReconciliationError as e:
                notes["a10_fault"] = {
                    "raised": type(e).__name__, "str": str(e),
                    "world_exec_count": br.runtime.execution_count(),
                    "world_custodian_now": EffectiveWorld(br.runtime).effective("custodian", "lamp").value,
                    "receipts_before_reconcile": len(sess.plan_book.receipts),
                    "a_belief_custodian_a_before_sync": br.cognition.view_for("a").belief_status("custodian", "lamp", "a").value,
                    "pending_commands": sess.has_pending_reconciliation,
                }
                tlog("T2 乙交接已写世界但同步前中断", "b", {"a_知悉保管": notes["a10_fault"]["a_belief_custodian_a_before_sync"]},
                     {"custodian_obj": notes["a10_fault"]["world_custodian_now"], "pending": True})
            else:
                raise AssertionError("A10 注入点未触发 PendingReconciliationError")
            finally:
                br.sync_cognition = orig_sync

            # 待核对期间拒绝同票或新写（测试期望由外部 P 用例另测；这里检查对账恢复）
            rec_b1 = sess.reconcile()
            rec_b2 = sess.reconcile()
            notes["a10_reconcile_1"] = dict(rec_b1)
            notes["a10_reconcile_2"] = dict(rec_b2)
            notes["a10_world_exec_after_reconcile"] = br.runtime.execution_count()
            notes["a10_receipts_after_reconcile"] = len(sess.plan_book.receipts)
            notes["a10_a_belief_after_sync"] = br.cognition.view_for("a").belief_status("custodian", "lamp", "a").value
            tlog("T2 对账补齐同步与回执", "b", {"a_知悉保管": notes["a10_a_belief_after_sync"]},
                 {"exec_world": br.runtime.execution_count(), "reconciled": rec_b1.get("reconciled")})
        else:
            out_b = sess.commit_step(sp_b.ticket)
            tlog("T2 乙提交本步骤", "b", {"selection": sp_b.step.selection_type},
                 {"outcome": out_b.outcome, "receipt_result": out_b.receipt.result if out_b.receipt else None})
    else:
        tlog("T2 乙未产生写票（不行动）", "b", {"wait_reason": sp_b.step.wait_reason}, {"attempts_so_far": len(notes.get("x", []))})

    # T2 外部误导收据或冲突证据（另计，不进 PR09 消息计数）
    if spec["wrong_receipt"]:
        fx.deliver_external_message(br, sender="b", receiver="a",
                                    claims=(BeliefClaim("custodian", "lamp", "a", False, 2),),
                                    deliver_at=2, sent_time=2, update_mode="accept", tag="wrong-receipt")
        br.deliver_due()
        notes["a07_a_custodian_belief_t2"] = br.cognition.view_for("a").belief_status("custodian", "lamp", "a").value
    if spec["conflict_evidence"]:
        fx.deliver_external_message(br, sender="b", receiver="a",
                                    claims=(BeliefClaim("custodian", "lamp", "a", False, 2),
                                            BeliefClaim("custodian", "lamp", "b", False, 2)),
                                    deliver_at=2, sent_time=2, update_mode="keep_conflict", tag="conflict-custody")
        br.deliver_due()
        notes["a08_a_custodian_belief_t2"] = br.cognition.view_for("a").belief_status("custodian", "lamp", "a").value

    # T3 先推进时钟与投递本批消息（含外部公开截止信号）再重审与选路
    br.advance_clock(3)
    fx.send_external_time_signal(br, to_subjects=("a",), at_time=3, tag="t3")
    br.deliver_due()

    va_t3 = br.cognition.view_for("a")
    notes["a_t3_perceived_time"] = va_t3.perceived_time
    notes["a_t3_custodian_a_status"] = va_t3.belief_status("custodian", "lamp", "a").value
    ra_t3 = sess.review("a")
    sp_a3 = sess.preview_step("a")
    notes["a_t3"] = {
        "pr08_intention": (ra_t3.preview.next_step_intention or {}).get("method_id"),
        "selection_type": sp_a3.step.selection_type, "wait_reason": sp_a3.step.wait_reason,
        "end_reason": sp_a3.step.end_reason, "guard_status": sp_a3.step.guard_status,
        "has_ticket": sp_a3.ticket is not None,
    }

    if sp_a3.ticket is not None:
        if spec["zero_step_first"]:
            exec_before_zero = br.runtime.execution_count()
            pv_before_zero = sess.plan_book.instances[0].progress_version if len(sess.plan_book.instances) == 1 else None
            out_zero = sess.commit_step(sp_a3.ticket, step_budget=0)
            notes["a12_zero_budget"] = {
                "outcome": out_zero.outcome, "executed": out_zero.executed, "no_change": out_zero.no_change,
                "exec_delta": br.runtime.execution_count() - exec_before_zero,
                "receipt_added": out_zero.receipt is not None,
                "attempts_after_zero": compute_oracle(sess, br)["attempts"],
            }
            tlog("T3 零步骤预算尝试（不执行不移动游标）", "a", {"outcome": out_zero.outcome}, {"exec_delta": 0})
        out_a3 = sess.commit_step(sp_a3.ticket, step_budget=1)
        tlog("T3 甲提交本步（写入或纯进度）", "a", {"selection": sp_a3.step.selection_type},
             {"outcome": out_a3.outcome, "result": out_a3.receipt.result if out_a3.receipt else None,
              "receipt_replayed": out_a3.replayed})
    else:
        tlog("T3 甲停在等待（无写票也不纯进度）", "a", {"wait_reason": sp_a3.step.wait_reason}, {})

    # T4 截止信号与迟到消息：外部报时投递后各自按可见证据重审（不触发第二轮补救计划）
    br.advance_clock(4)
    fx.send_external_time_signal(br, to_subjects=("a", "b"), at_time=4, tag="t4")
    br.deliver_due()
    ra_t4 = sess.review("a")
    rb_t4 = sess.review("b")

    la_t4 = sess.goal_book.ledger_for("a")
    lb_t4 = sess.goal_book.ledger_for("b")
    notes["a_goal_t4"] = [{"goal_id": e.goal_id, "state": e.state, "subjective_satisfied": e.subjective_satisfied.value,
                           "progress_status": e.progress_status.value, "end_reason": e.end_reason,
                           "satisfied_fact_time": e.satisfied_fact_time} for e in la_t4.entries]
    notes["b_goal_t4"] = [{"goal_id": e.goal_id, "state": e.state, "subjective_satisfied": e.subjective_satisfied.value,
                           "progress_status": e.progress_status.value} for e in lb_t4.entries]
    notes["plan_instances_final"] = [{"owner_id": i.owner_id, "status": i.status, "node_id": i.node_id,
                                      "end_reason": i.end_reason, "subject_progress": i.subject_progress}
                                     for i in sess.plan_book.instances]
    tlog("T4 各自按可见证据重审并对照后台", "both", {"a_goals": notes["a_goal_t4"]},
         {"final_custodian": EffectiveWorld(br.runtime).effective("custodian", "lamp").value,
          "committed_events": br.runtime.execution_count()})

    oracle = compute_oracle(sess, br)
    return ScenarioResult(case_id=case_id, manager=mgr, branch=br, session=sess,
                          oracle=oracle, trace=trace, notes=notes)
