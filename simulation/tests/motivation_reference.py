"""PR08 实验 A–D 的独立参照（手写预期表与独立规则函数）。

严禁导入 `simulation.motivation`（不调用被测生成器、排序器、预览器或修订器为自己出答案）。
只用纯 Python 标量/字典和字符串形式四值结果。
"""
from __future__ import annotations

# 四值字符串参照，不依赖被测四值汇总代码
TRUE, FALSE, UNKNOWN, BOTH = "True", "False", "Unknown", "Both"

A_EXPECTED = {
    "A0": {"food_present": False, "roster_present": True, "family_resp": True,
           "shortage_belief_status": UNKNOWN, "objective_food": FALSE},
    "A1": {"food_present": True, "roster_present": True, "family_resp": True,
           "food_winner": True, "app_timely": True, "approver_is_superior": True,
           "objective_food": FALSE, "commitment_origin_spontaneous": True},
    "A2": {"same_subjective_as_A1": True, "objective_food": TRUE, "objective_differs_from_A1": True},
    "A3": {"self_satisfied": True, "family_resp": True, "prior_ledger_entries_unchanged": True,
           "objective_food": TRUE, "received_message_grew": True},
    "A4": {"same_subjective_as_A3": True, "self_satisfied": True, "objective_food": FALSE,
           "correction_needed_to_change": True},
    "A5": {"same_goal_id_as_A1": True, "food_present": True, "app_timely": False,
           "app_not_in_available_methods": True},
}

B_ROWS = (
    {"key": "family", "priority_order": ("family_food", "duty_roster"), "expected_winner_role": "food",
     "expected_roster_adopted": False},
    {"key": "duty", "priority_order": ("duty_roster", "family_food"), "expected_winner_role": "roster",
     "expected_roster_adopted": True},
    {"key": "no_order_tie", "priority_order": (), "expected_winner_role": None, "expected_kind": "undecided_tie"},
    {"key": "no_order_inertia", "priority_order": (), "prior_role": "roster", "inertia_on_tie": True,
     "expected_winner_role": "roster", "expected_kind": "inertia_continue"},
)


def ref_resolve_slot(candidates, priority_order, prior_adopted_ids, time_capacity, inertia_on_tie):
    """独立参照：按任务书 §4.2 先窗口紧迫、再个人优先关系、平局按有来源惯性或保持未决。

    `candidates` 为字典列表：`{"key": 语义名, "window_end": 数字或 None}`，返回 `(winner_key 或 None, 规则名)`。
    """
    n = len(candidates)
    if n == 0:
        return None, "none"
    if time_capacity is None or n <= time_capacity:
        return "COEXIST", "coexist"

    def rank(c):
        w = c["window_end"] if c["window_end"] is not None else 10 ** 9
        # 先比窗口更早关闭（越小越紧迫）
        p = priority_order.index(c["key"]) if c["key"] in priority_order else len(priority_order)
        return (w, p)

    best_r = min(rank(c) for c in candidates)
    top = [c for c in candidates if rank(c) == best_r]
    rule_name = "window" if min(c["window_end"] if c["window_end"] is not None else 10 ** 9 for c in candidates) != \
        max(c["window_end"] if c["window_end"] is not None else 10 ** 9 for c in candidates) else "priority"
    if len(top) == 1:
        return top[0]["key"], rule_name
    prior_top = [c for c in top if c["key"] in prior_adopted_ids]
    if inertia_on_tie and len(prior_top) == 1:
        return prior_top[0]["key"], "inertia"
    return None, "undecided"


C_EXPECTED = {
    "no_reason_reject_keep": {"goal_retained_or_suspended_not_deleted": True, "malice_believed": False},
    "approved_unpaid": {"self_satisfied": False, "progress_recorded": True, "objective_delivered": False},
    "trusted_receipt": {"self_satisfied": True, "closed_self": True, "pursuing": False},
    "false_receipt": {"self_satisfied": True, "objective_satisfied": False},
    "both_same_fact_time": {"belief_status": BOTH, "self_status": BOTH},
    "diff_fact_time": {"is_both_without_fact_filter": False},
    "keep_vs_pause": {"keep_state": "adopted", "pause_state": "suspended", "personality_unchanged": True},
    "reopen_before": {"same_goal_id": True, "state": "adopted", "prior_revision_kept": True},
    "late_remedy": {"original_end_reason": "expired_unfulfilled_at_deadline", "distinct_remedy_id": True},
    "false_report": {"self_inquiry_status": TRUE, "answer_correct": False},
}

D_EXPECTED = {
    "D1_early_fork_no_future": True,
    "D2_subjective_same_objective_split": True,
    "D2_single_commit": True,
    "D3_org_statuses": ("approved", "rejected", "unauthorized", "proposed"),
    "D4_zero_reviews": 0,
    "D4_wake_target_only": True,
    "D4_initial_event_counters_separate": True,
}


def ref_exp_a(role_key: str) -> dict:
    return A_EXPECTED[role_key]


def ref_exp_c(key: str) -> dict:
    return C_EXPECTED[key]
