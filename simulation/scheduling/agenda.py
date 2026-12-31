"""纯议程与唤醒队列逻辑：最早时点、稳定排序、同批合并、轮转游标与去重（不读世界或业务状态）。"""
from __future__ import annotations

from .errors import SchedulingInputError
from .model import MergedWake, TimeChoice, _check_time_value

INTAKE_CATEGORY_RANK = {"reschedule": 0, "message": 1, "time_signal": 2}


def intake_sort_key(item):
    return (INTAKE_CATEGORY_RANK[item.kind], item.source_seq, item.input_id)


def order_intake_inputs(inputs) -> tuple:
    return tuple(sorted(tuple(inputs), key=intake_sort_key))


def select_next_time(*, candidate_times, current_time, until, has_current_work: bool) -> TimeChoice:
    """until=None 表示不设视界上界（仅用于有有限预算兜底的 step/续跑内部）。"""
    _check_time_value(current_time, "current_time")
    if until is not None:
        _check_time_value(until, "until")
        if until < current_time:
            raise SchedulingInputError(f"字段 until 不能早于当前世界时刻：until={until} < current={current_time}")
    for t in candidate_times:
        _check_time_value(t, "candidate_time")
    cands = tuple(candidate_times)
    due_now = [t for t in cands if t <= current_time]
    if has_current_work or due_now:
        return TimeChoice(target_time=current_time, advance_to=None, reason="work_at_current")
    future = sorted(t for t in cands if t > current_time)
    if not future:
        if until is not None and until == current_time:
            return TimeChoice(target_time=current_time, advance_to=None, reason="at_until_closed")
        return TimeChoice(target_time=None, advance_to=None, reason="none_quiescent")
    t_min = future[0]
    if until is None or t_min <= until:
        return TimeChoice(target_time=t_min, advance_to=t_min, reason="advance_to_due")
    if until > current_time:
        return TimeChoice(target_time=until, advance_to=until, reason="advance_to_until")
    return TimeChoice(target_time=current_time, advance_to=None, reason="at_until_closed")


def merge_subject_reasons(reasons) -> MergedWake:
    items = tuple(reasons)
    if not items:
        raise SchedulingInputError("merge_subject_reasons 不接受空理由列表")
    by_id = {}
    subject_id = items[0].subject_id
    for r in items:
        if r.subject_id != subject_id:
            raise SchedulingInputError("merge_subject_reasons 只能合并同一主体的理由")
        prev = by_id.get(r.reason_id)
        if prev is not None and (prev.kind, prev.subject_id, prev.at, prev.refs) != (r.kind, r.subject_id, r.at, r.refs):
            raise SchedulingInputError(f"字段 wake_reason_conflict 同 reason_id {r.reason_id} 内容不一致")
        by_id[r.reason_id] = r
    refs = sorted({ref for r in by_id.values() for ref in r.refs})
    kinds = sorted({r.kind for r in by_id.values()})
    reason_ids = sorted(by_id)
    return MergedWake(subject_id=subject_id, kinds=tuple(kinds), refs=tuple(refs), reason_ids=tuple(reason_ids))


def rotate_seats(seats, start_index: int) -> tuple:
    s = tuple(seats)
    if isinstance(start_index, bool) or not isinstance(start_index, int) or start_index < 0 or start_index >= len(s):
        raise SchedulingInputError(f"字段 seat_cursor 越界或类型非法：{start_index!r}（席位长度 {len(s)}）")
    return s[start_index:] + s[:start_index]


def next_cursor_after_round(seats, first_participant_id: str) -> int:
    s = tuple(seats)
    if first_participant_id not in s:
        raise SchedulingInputError(f"首轮实际参与者 {first_participant_id!r} 不在席位列表 {s} 中")
    return (s.index(first_participant_id) + 1) % len(s)


def participants_in_seat_order(seats, start_index: int, active_subject_ids) -> tuple:
    active = set(active_subject_ids)
    ordered = rotate_seats(seats, start_index)
    bad = sorted(active - set(ordered))
    if bad:
        raise SchedulingInputError(f"待唤醒主体不在声明席位中：{bad}")
    return tuple(sid for sid in ordered if sid in active)


__all__ = [
    "INTAKE_CATEGORY_RANK", "intake_sort_key", "order_intake_inputs", "select_next_time",
    "merge_subject_reasons", "rotate_seats", "next_cursor_after_round", "participants_in_seat_order",
]
