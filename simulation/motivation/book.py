"""多主体账本集合与唤醒/预算统计（后台功能辅助）：函数式不可变更新，区分初始化与事件后重审。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType

from .apply import ApplyOutcome, apply_decision
from .errors import LedgerConflictError
from .ledger import GoalLedger
from .util import freeze_json, thaw_json

_STATS_KEYS = ("initial_reviews", "event_reviews", "woken_subjects_total", "wake_events",
               "rule_checks_total", "deliberations_total", "applied_count", "unchanged_apply_count")


def _zero_stats() -> dict:
    return {k: 0 for k in _STATS_KEYS}


@dataclass(frozen=True)
class MotivationBook:
    """同一历史分支上一组主体目标账本的不可变集合与累计统计。"""

    history_ref: str
    ledgers: MappingProxyType
    stats: MappingProxyType

    def __post_init__(self):
        object.__setattr__(self, "ledgers", freeze_json(dict(self.ledgers)))
        s = dict(self.stats)
        for k in _STATS_KEYS:
            s.setdefault(k, 0)
        object.__setattr__(self, "stats", freeze_json(s))

    def ledger_for(self, subject_id: str) -> GoalLedger | None:
        return self.ledgers.get(subject_id)

    def to_dict(self) -> dict:
        return {
            "history_ref": self.history_ref,
            "ledgers": {sid: l.to_dict() for sid, l in sorted(self.ledgers.items())},
            "stats": thaw_json(self.stats),
        }

    def apply_for(self, branch, subject_input, preview, *, profile, strategy, templates, methods=(), phase="initial"):
        if str(branch.history_id) != self.history_ref:
            raise LedgerConflictError("MotivationBook 绑定分支与 apply 分支不一致")
        if phase not in ("initial", "event"):
            raise LedgerConflictError("phase 只能是 initial 或 event")
        sid = subject_input.subject_id
        old_l = self.ledgers.get(sid)
        if old_l is None:
            raise LedgerConflictError(f"集合中不存在主体 {sid} 的账本")
        outcome = apply_decision(branch, subject_input, preview, old_l, profile=profile, strategy=strategy,
                                 templates=templates, methods=methods)
        s = dict(thaw_json(self.stats))
        r_per = int(preview.reviews_performed)
        if phase == "initial":
            s["initial_reviews"] += r_per
        else:
            s["event_reviews"] += r_per
        s["rule_checks_total"] += int(preview.metrics.get("rule_checks", 0))
        s["deliberations_total"] += int(preview.deliberations)
        if outcome.record.changed:
            s["applied_count"] += 1
        else:
            s["unchanged_apply_count"] += 1
        ledgers_new = dict(self.ledgers)
        ledgers_new[sid] = outcome.ledger
        return BookApplyResult(book=MotivationBook(self.history_ref, ledgers_new, s), outcome=outcome)


@dataclass(frozen=True)
class BookApplyResult:
    book: MotivationBook
    outcome: ApplyOutcome


def woken_subjects_by_view_change(before_views: dict, after_views: dict) -> tuple:
    """按 PR04 `SubjectView.fingerprint()` 判定哪些主体因真实投递/观察发生了可见视图变化。"""
    out = []
    for sid, after_v in sorted(after_views.items()):
        before_v = before_views.get(sid)
        if before_v is None or before_v.fingerprint() != after_v.fingerprint():
            out.append(sid)
    return tuple(out)
