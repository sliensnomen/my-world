"""研究者日志、主体可见解释、业务投影与成本整理（只读公开状态，绝不写回主体输入）。"""
from __future__ import annotations

import tracemalloc
from collections.abc import Mapping

from .model import RunReport


def _plain(v):
    if isinstance(v, Mapping):
        return {k: _plain(val) for k, val in v.items()}
    if isinstance(v, (tuple, list)):
        return [_plain(x) for x in v]
    return v


def subject_explanation(*, branch, session, subject_id: str, last_turn: dict | None) -> dict:
    """主体侧可见说明：只含本人视图与 PR08 账本公开状态，不携带后台结果或隐藏世界真值。"""
    v = branch.cognition.view_for(subject_id)
    ledger = session.goal_book.ledger_for(subject_id)
    goals = []
    if ledger is not None:
        for e in sorted(ledger.entries, key=lambda x: x.goal_id):
            goals.append({
                "state": e.state,
                "subjective_satisfied": e.subjective_satisfied.value,
                "progress_status": e.progress_status.value,
                "pursuing": bool(e.pursuing),
            })
    last = last_turn or {}
    wb = last.get("wake_basis") or {}
    return {
        "perceived_time": v.perceived_time,
        "goal_states": goals,
        "last_selection_type": last.get("selection_type"),
        "last_wait_reason": last.get("wait_reason"),
        "last_end_reason": last.get("end_reason"),
        "wake_kinds": list(wb.get("kinds", ())) if isinstance(wb, Mapping) else [],
    }


def build_run_report(*, stop_reason, now, next_due, phase, pending_count, work_used, work_limit,
                     call_metrics_delta, cum_metrics, audit_slice, branch, session,
                     decision_subjects, committed_events_total, envelope_total, wall_seconds) -> RunReport:
    turn_slice = [e for e in audit_slice if e.get("kind") == "turn"]
    intake_slice = [e for e in audit_slice if e.get("kind") == "input"]
    delivery_batch_slice = [e for e in audit_slice if e.get("kind") == "deliver_due"]
    reconcile_slice = [e for e in audit_slice if e.get("kind") == "reconcile"]
    ordered_turns = tuple(t["subject_id"] for t in turn_slice)
    last_turn_by_sid = {}
    for t in turn_slice:
        last_turn_by_sid[t["subject_id"]] = t

    subjects = {}
    for sid in decision_subjects:
        subjects[sid] = subject_explanation(
            branch=branch, session=session, subject_id=sid, last_turn=last_turn_by_sid.get(sid))

    counts = {
        "review_calls": call_metrics_delta.get("reviews", 0),
        "preview_calls": call_metrics_delta.get("previews", 0),
        "commit_calls": call_metrics_delta.get("commits", 0),
        "deliver_due_calls": call_metrics_delta.get("deliver_due_calls", 0),
        "advance_clock_calls": call_metrics_delta.get("advance_clock_calls", 0),
        "reconcile_calls": call_metrics_delta.get("reconciles", 0),
        "reschedule_calls": call_metrics_delta.get("reschedule_calls", 0),
        "external_sends": call_metrics_delta.get("external_sends", 0),
        "turns_completed": len(turn_slice),
        "delivery_items_scanned": call_metrics_delta.get("delivery_items_scanned", 0),
        "observation_scans": call_metrics_delta.get("observation_scans", 0),
        "queue_checks": call_metrics_delta.get("queue_checks", 0),
        "messages_sent_total": call_metrics_delta.get("external_sends", 0) + 0,
        "committed_events_total": int(committed_events_total),
        "envelopes_total": int(envelope_total),
        "plan_receipts_total": len(session.plan_book.receipts),
        "plan_message_receipts": sum(1 for r in session.plan_book.receipts if r.effect_kind == "message"),
        "plan_event_receipts": sum(1 for r in session.plan_book.receipts if r.effect_kind == "event"),
        "observations_harvested_cum": cum_metrics.get("_observations_harvested", 0),
        "pending_reconciliation": 1 if session.has_pending_reconciliation else 0,
    }
    counts["messages_sent_total"] = sum(1 for r in session.plan_book.receipts if r.effect_kind == "message")

    researcher = {
        "stop_reason": stop_reason,
        "now": now,
        "next_due": next_due,
        "phase": phase,
        "pending_count": pending_count,
        "ordered_turns": list(ordered_turns),
        "turns": _plain(turn_slice),
        "audit_log": _plain(audit_slice),
        "intake_inputs": [_plain(e) for e in intake_slice],
        "delivery_batches": [_plain(e) for e in delivery_batch_slice],
        "reconcile_results": [_plain(e.get("result_summary", {})) for e in reconcile_slice],
        "work_used": work_used,
        "work_limit": work_limit,
        "pending_reconciliation": bool(session.has_pending_reconciliation),
        "cost": {"wall_seconds": wall_seconds},
    }
    audit_refs = tuple(f"a{entry['seq']}" for entry in audit_slice)
    return RunReport(
        stop_reason=stop_reason, now=now, next_due=next_due, phase=phase,
        pending_count=pending_count, work_used=work_used, work_limit=work_limit,
        counts=counts, audit_refs=audit_refs, researcher=researcher, subjects=subjects,
    )


def measure_peak_memory(fn):
    """独立内存跟踪工具（供成本小实验显式调用；与计时分开，不进入正常 run 路径）。"""
    tracemalloc.start()
    try:
        res = fn()
        _, peak = tracemalloc.get_traced_memory()
        return res, peak
    finally:
        tracemalloc.stop()


__all__ = ["build_run_report", "subject_explanation", "measure_peak_memory"]
