"""目标自评判据：只读 PR04 `SubjectView`（使用其 `belief_status`/`current_value` 四值语义，不另造真值系统）。"""
from __future__ import annotations

from simulation import Status
from simulation.cognition.view import SubjectView

from .model import GoalSpec


def _belief_window_items(group, axis: str, exclusive_axes) -> tuple:
    if group is None or not group.evidence:
        return ()
    if axis not in exclusive_axes:
        return tuple(group.evidence)
    def k(ft):
        return (ft is not None, ft if ft is not None else 0)
    top = max(k(e.fact_time) for e in group.evidence)
    return tuple(e for e in group.evidence if k(e.fact_time) == top)


def evaluate_subjective_goal(goal: GoalSpec, view: SubjectView, *, prior_entry=None) -> dict:
    """只读主体视图评估目标：区分事实时点、获知时点、首次满足时点与当前重审时点（纯证据函数，不依赖审议批次）。

    - `achieve`：在当前仍相信目标成立的前提下，取所有「当前仍相信在该事实时点成立」窗口中最早的事实时点作为
      完成事实时点 `satisfied_fact_time`，以它对照期限判 `status`（按时自评满足）与 `met_on_time`；`progress_status`
      表示当前状态是否满足；`known_on_time` 单独标记获知是否及时。`prior_entry` 参数仅为调用兼容保留，不用于覆盖证据结论。
    - `maintain` / `avoid`：在区间内各事实时点逐项查违例与覆盖——已证违例判 `False`，冲突保留 `Both`，
      覆盖不足或时段未结束保留 `Unknown`。
    """
    now = view.perceived_time
    st = view.belief_status(goal.axis, goal.object_id, goal.expected_value)
    group = next((b for b in view.beliefs if b.axis == goal.axis and b.subject == goal.object_id), None)
    interval_complete = True
    progress_status = st
    answer = None
    met_on_time = None
    known_on_time = None
    satisfied_fact_time = None
    satisfied_learned_time = None
    satisfaction_ev_refs = ()
    violation_fact_times = ()
    coverage_complete = False

    if goal.goal_type == "achieve":
        # 纯证据判据：完成事实由当前各事实时点窗口的信念决定，不依赖历史审议批次或旧 end_reason
        win = _belief_window_items(group, goal.axis, view.exclusive_axes)
        sup = [e for e in win if e.support and e.value == goal.expected_value]
        obs_learned = {o.obs_id: o.learned_time for o in view.observations}
        lts = sorted({obs_learned[e.obs_id] for e in sup if e.obs_id in obs_learned and obs_learned[e.obs_id] is not None})
        if st is Status.TRUE:
            group_fts = sorted({e.fact_time for e in group.evidence if e.fact_time is not None}) if group is not None else []
            true_fts = [ft for ft in group_fts if view.belief_status(goal.axis, goal.object_id, goal.expected_value, fact_time=ft) is Status.TRUE]
            satisfied_fact_time = true_fts[0] if true_fts else None
            win_sup = ([e for e in group.evidence if e.fact_time == satisfied_fact_time and e.support and e.value == goal.expected_value]
                       if (group is not None and satisfied_fact_time is not None) else sup)
            satisfaction_ev_refs = tuple(sorted({e.ev_id for e in win_sup}))
            lts_win = sorted({obs_learned[e.obs_id] for e in win_sup if e.obs_id in obs_learned and obs_learned[e.obs_id] is not None})
            satisfied_learned_time = lts_win[0] if lts_win else (lts[0] if lts else now)
            progress_status = Status.TRUE
            if goal.deadline is None:
                status, met_on_time = Status.TRUE, True
            elif satisfied_fact_time is None:
                status, met_on_time = Status.UNKNOWN, None
            elif satisfied_fact_time <= goal.deadline:
                status, met_on_time = Status.TRUE, True
            else:
                status, met_on_time = Status.FALSE, False
            known_on_time = (satisfied_learned_time <= goal.deadline
                             if (goal.deadline is not None and satisfied_learned_time is not None) else None)
        else:
            status = st
            progress_status = st
            met_on_time = False if st is Status.FALSE else None
            satisfied_fact_time = None
            satisfied_learned_time = None
            satisfaction_ev_refs = ()

    elif goal.goal_type == "maintain":
        end_t = goal.window_end if goal.window_end is not None else goal.deadline
        start_t = goal.window_start
        interval_complete = end_t is not None and now is not None and now >= end_t
        progress_status = st
        pts = tuple(sorted({e.fact_time for e in group.evidence
                            if e.fact_time is not None and (start_t is None or e.fact_time >= start_t)
                            and (end_t is None or e.fact_time <= end_t)})) if group is not None else ()
        pst = {ft: view.belief_status(goal.axis, goal.object_id, goal.expected_value, fact_time=ft) for ft in pts}
        violation_fact_times = tuple(ft for ft in pts if pst[ft] is Status.FALSE)
        both_fts = tuple(ft for ft in pts if pst[ft] is Status.BOTH)
        start_covered = True if start_t is None else (bool(pts) and pts[0] <= start_t)
        if violation_fact_times:
            status = Status.FALSE
        elif both_fts:
            status = Status.BOTH
        elif not interval_complete:
            status = Status.UNKNOWN
        elif not pts or not start_covered or any(pst[ft] is not Status.TRUE for ft in pts):
            status = Status.UNKNOWN
        else:
            status = Status.TRUE
            coverage_complete = True

    elif goal.goal_type == "avoid":
        end_t = goal.window_end if goal.window_end is not None else goal.deadline
        start_t = goal.window_start
        interval_complete = end_t is not None and now is not None and now >= end_t
        bad_now = view.belief_status(goal.axis, goal.object_id, goal.expected_value)
        progress_status = Status.TRUE if bad_now is Status.FALSE else (Status.FALSE if bad_now is Status.TRUE else bad_now)
        pts = tuple(sorted({e.fact_time for e in group.evidence
                            if e.fact_time is not None and (start_t is None or e.fact_time >= start_t)
                            and (end_t is None or e.fact_time <= end_t)})) if group is not None else ()
        pst = {ft: view.belief_status(goal.axis, goal.object_id, goal.expected_value, fact_time=ft) for ft in pts}
        violation_fact_times = tuple(ft for ft in pts if pst[ft] is Status.TRUE)
        both_fts = tuple(ft for ft in pts if pst[ft] is Status.BOTH)
        start_covered = True if start_t is None else (bool(pts) and pts[0] <= start_t)
        if violation_fact_times:
            status = Status.FALSE
        elif both_fts:
            status = Status.BOTH
        elif not interval_complete:
            status = Status.UNKNOWN
        elif pts and start_covered and all(pst[ft] is Status.FALSE for ft in pts):
            status = Status.TRUE
            coverage_complete = True
        else:
            status = Status.UNKNOWN

    elif goal.goal_type == "inquire":
        answer = view.current_value(goal.axis, goal.object_id)
        status = Status.TRUE if answer is not None else Status.UNKNOWN
        progress_status = status
    else:
        raise ValueError(f"未知目标类型：{goal.goal_type!r}")

    return {
        "status": status, "progress_status": progress_status,
        "interval_complete": interval_complete, "met_on_time": met_on_time, "answer": answer,
        "raw_belief_status": st, "known_on_time": known_on_time,
        "satisfied_fact_time": satisfied_fact_time, "satisfied_learned_time": satisfied_learned_time,
        "satisfaction_evidence_refs": satisfaction_ev_refs,
        "violation_fact_times": violation_fact_times, "coverage_complete": coverage_complete,
    }


def origin_groups_for_claims(view: SubjectView, axis: str, subject: str, value: str, fact_time=None) -> tuple[tuple, tuple]:
    """读取某命题当前有效窗口内的证据局部引用与可见共同出处分组。

    只使用 `SubjectView` 的 `EvidenceView.origin_label` 与本地 `ev_id`，不读取后台真实发件人/来源。
    返回 `(evidence_refs, origin_labels)`，均排序去重。若证据的 origin_label 为空，用固定未知标记归组并交给调用方标 unknown。
    """
    group = next((b for b in view.beliefs if b.axis == axis and b.subject == subject), None)
    if group is None:
        return (), ()
    items = [e for e in group.evidence if e.fact_time == fact_time] if fact_time is not None else _latest_window(view, group)
    refs = tuple(sorted({e.ev_id for e in items}))
    labels = tuple(sorted({e.origin_label if e.origin_label else "unknown-origin" for e in items}))
    return refs, labels


def _latest_window(view: SubjectView, group):
    if group.axis in view.exclusive_axes:
        fts = [e.fact_time for e in group.evidence]
        if fts and any(ft is not None for ft in fts):
            max_ft = max((ft for ft in fts if ft is not None), default=None)
            return tuple(e for e in group.evidence if e.fact_time == max_ft)
    return tuple(group.evidence)
