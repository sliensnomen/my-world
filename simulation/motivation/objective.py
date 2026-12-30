"""客观核验（后台专用）：独立读取被授权的运行时事实与目标判据，不回填人物账本或主体输入。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Status
from simulation.execution.effective import EffectiveWorld

from .model import GoalSpec


@dataclass(frozen=True)
class ObjectiveAssessment:
    """目标在指定时刻的世界内核验结论；只供外部核验与研究报告，不写入人物信念。"""

    goal_id: str
    objective_status: Status
    progress_status: Status
    interval_complete: bool
    met_on_time: bool | None
    checked_time: float | int | None
    objective_value: str | None
    answer_correct: bool | None = None
    interval_verified: bool | None = None
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "goal_id": self.goal_id, "objective_status": self.objective_status.value,
            "progress_status": self.progress_status.value,
            "interval_complete": self.interval_complete, "met_on_time": self.met_on_time,
            "checked_time": self.checked_time, "objective_value": self.objective_value,
            "answer_correct": self.answer_correct,
            "interval_verified": self.interval_verified, "reason": self.reason,
        }


def objective_proposition_status(goal: GoalSpec, runtime) -> tuple[Status, str | None]:
    """返回命题 `axis == expected_value` 在 PR02 `EffectiveWorld` 上的四值状态与当前有效值。"""
    world = EffectiveWorld(runtime)
    if goal.axis == "existence":
        st, _, _ = world.existence_of(goal.object_id)
        expected_true = goal.expected_value in ("yes", "true", "exist")
        mapped = st if expected_true else (Status.FALSE if st is Status.TRUE else (Status.TRUE if st is Status.FALSE else st))
        return mapped, goal.expected_value if st is Status.TRUE else None
    ev = world.effective(goal.axis, goal.object_id)
    if ev.value is None:
        return (Status.BOTH if ev.base_status is Status.BOTH else Status.UNKNOWN), None
    if ev.base_undecided and ev.base_status is Status.BOTH and ev.source != "event":
        return Status.BOTH, ev.value
    return (Status.TRUE if ev.value == goal.expected_value else Status.FALSE), ev.value


def evaluate_objective_goal(goal: GoalSpec, runtime, *, checked_time=None) -> ObjectiveAssessment:
    """用 PR02 `EffectiveWorld` 的有效值核验目标状态在指定时刻的客观满足情况。

    `checked_time` 显式给定只用于解释时间口径（不推进或回退世界时钟）；精确历史截面应由调用方在对应检查点恢复出的 runtime 上核验。
    """
    now = runtime.clock().now if checked_time is None else checked_time
    prop_st, val = objective_proposition_status(goal, runtime)
    interval_complete = True
    progress_status = prop_st
    met_on_time = None
    answer_correct = None
    objective_value = val
    interval_verified = True
    reason = "current_cross_section"

    if goal.goal_type == "achieve":
        status = prop_st
        if prop_st is Status.TRUE:
            met_on_time = True if goal.deadline is None or now is None or now <= goal.deadline else False
            status = Status.TRUE if (goal.deadline is None or now is None or now <= goal.deadline) else Status.FALSE
        elif goal.deadline is not None and now is not None and now > goal.deadline:
            status = Status.BOTH if prop_st is Status.BOTH else Status.FALSE
            met_on_time = False
    elif goal.goal_type in ("maintain", "avoid"):
        start_t = goal.window_start
        end_t = goal.window_end if goal.window_end is not None else goal.deadline
        interval_complete = end_t is not None and now is not None and now >= end_t
        is_point = (start_t is not None and end_t is not None and start_t == end_t and now == start_t)
        progress_status = prop_st if goal.goal_type == "maintain" else (
            Status.TRUE if prop_st is Status.FALSE else (Status.FALSE if prop_st is Status.TRUE else prop_st))
        if is_point:
            interval_verified = True
            reason = "instantaneous_point_verified_by_current_value"
            status = prop_st if goal.goal_type == "maintain" else progress_status
        else:
            # 未定义区间历史截面查询接口时，不得只凭当前截面值认证整个维持/避免区间
            interval_verified = False
            reason = "interval_history_not_queried_current_value_insufficient"
            status = Status.UNKNOWN
    elif goal.goal_type == "inquire":
        objective_value = val if prop_st is not Status.BOTH else None
        status = Status.TRUE if objective_value is not None else Status.UNKNOWN
    else:
        raise ValueError(f"未知目标类型：{goal.goal_type!r}")

    return ObjectiveAssessment(
        goal_id=goal.goal_id, objective_status=status, progress_status=progress_status,
        interval_complete=interval_complete, met_on_time=met_on_time, checked_time=now,
        objective_value=objective_value, answer_correct=answer_correct,
        interval_verified=interval_verified, reason=reason,
    )


def compare_inquiry_answer(assessment: ObjectiveAssessment, subjective_answer: str | None) -> bool | None:
    """核对人物自认查明的答案是否与客观确定值一致（客观值未确定或人物无答案时返回 None）。"""
    if subjective_answer is None or assessment.objective_value is None:
        return None
    return subjective_answer == assessment.objective_value
