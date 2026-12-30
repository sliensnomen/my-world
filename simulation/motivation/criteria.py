"""目标自评判据：只读 PR04 `SubjectView`（使用其 `belief_status`/`current_value` 四值语义，不另造真值系统）。"""
from __future__ import annotations

from simulation import Status
from simulation.cognition.view import SubjectView

from .model import GoalSpec


def evaluate_subjective_goal(goal: GoalSpec, view: SubjectView) -> dict:
    """返回 `status`（最终自评是否满足）、`progress_status`（当前状态）、`interval_complete`、`met_on_time` 与 `answer`。

    - `achieve`：期限内人物相信目标状态成立（`belief_status` 为 True）即自评达成；一条错误收据也会使自评 True，
      客观核验是否成立交给 `objective.py`，这里绝不读取后台事实。
    - `maintain`：时段未结束只能报告 `progress_status`，`status` 不会提前报 True。
    - `avoid`：`expected_value` 表示要避免的状态值；只有到时段结束且期间有明确否定证据（False）才判全程合规 True；
      未知（Unknown）或冲突（Both）既不当作已违规也不当作全程合规证实。
    - `inquire`：`answer` 为人物当前唯一为 True 的信念答案（`current_value`）；有确定答案时自认查明 `status=True`，
      答案是否与客观事实一致由 `objective.py` 单独核验。
    """
    now = view.perceived_time
    st = view.belief_status(goal.axis, goal.object_id, goal.expected_value)
    interval_complete = True
    progress_status = st
    answer = None
    met_on_time = None

    if goal.goal_type == "achieve":
        status = st
        if st is Status.TRUE:
            met_on_time = True if goal.deadline is None or now is None or now <= goal.deadline else False
            status = Status.TRUE if (goal.deadline is None or now is None or now <= goal.deadline) else Status.FALSE
        elif st in (Status.FALSE, Status.BOTH) and goal.deadline is not None and now is not None and now > goal.deadline:
            met_on_time = False
    elif goal.goal_type == "maintain":
        end_t = goal.window_end if goal.window_end is not None else goal.deadline
        interval_complete = end_t is not None and now is not None and now >= end_t
        progress_status = st
        status = st if (interval_complete and st is Status.TRUE) else (
            Status.FALSE if st is Status.FALSE else Status.UNKNOWN)
    elif goal.goal_type == "avoid":
        bad_st = st  # expected_value 为要避免的状态值
        if bad_st is Status.FALSE:
            progress_status = Status.TRUE
        elif bad_st is Status.TRUE:
            progress_status = Status.FALSE
        else:
            progress_status = bad_st
        end_t = goal.window_end if goal.window_end is not None else goal.deadline
        interval_complete = end_t is not None and now is not None and now >= end_t
        status = progress_status if interval_complete else Status.UNKNOWN
    elif goal.goal_type == "inquire":
        answer = view.current_value(goal.axis, goal.object_id)
        status = Status.TRUE if answer is not None else Status.UNKNOWN
        progress_status = status
    else:
        raise ValueError(f"未知目标类型：{goal.goal_type!r}")

    return {
        "status": status, "progress_status": progress_status,
        "interval_complete": interval_complete, "met_on_time": met_on_time, "answer": answer,
        "raw_belief_status": st,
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
