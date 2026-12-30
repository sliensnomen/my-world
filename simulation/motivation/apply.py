"""显式应用决定与版本账本链式回放（后台层）：只改本模块 GoalLedger，绝不写 PR03/04/05 正式状态。"""
from __future__ import annotations

from dataclasses import dataclass, replace

from simulation.history import Branch

from .engine import DecisionPreview, config_digest_of
from .errors import DuplicateDecisionError, LedgerConflictError, MotivationError, MotivationLedgerError
from .ledger import GoalLedger, export_ledger, load_ledger
from .model import SubjectProfile, MotivationStrategy
from .util import freeze_json, thaw_json

APPLIED_RECORD_FORMAT = "canonlint-pr08-applied-decision-v1"


@dataclass(frozen=True)
class AppliedDecision:
    """一次已应用内在决定的可追溯记录；内嵌目标结果账本快照供链式回放核验。"""

    decision_id: str
    subject_id: str
    branch_history_ref: str
    from_ledger_version: int
    to_ledger_version: int
    ledger_digest_before: str
    ledger_digest_after: str
    changed: bool
    decision_origin: str  # spontaneous 或 external_intervention
    result_ledger_export: tuple

    def __post_init__(self):
        object.__setattr__(self, "result_ledger_export", freeze_json(thaw_json(self.result_ledger_export)))

    def to_dict(self) -> dict:
        return {
            "format": APPLIED_RECORD_FORMAT, "decision_id": self.decision_id,
            "subject_id": self.subject_id, "branch_history_ref": self.branch_history_ref,
            "from_ledger_version": self.from_ledger_version, "to_ledger_version": self.to_ledger_version,
            "ledger_digest_before": self.ledger_digest_before, "ledger_digest_after": self.ledger_digest_after,
            "changed": self.changed, "decision_origin": self.decision_origin,
            "result_ledger_export": thaw_json(self.result_ledger_export),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "AppliedDecision":
        if not isinstance(d, dict) or d.get("format") != APPLIED_RECORD_FORMAT:
            raise MotivationLedgerError("AppliedDecision 导出格式不符")
        return cls(
            decision_id=d["decision_id"], subject_id=d["subject_id"], branch_history_ref=d["branch_history_ref"],
            from_ledger_version=d["from_ledger_version"], to_ledger_version=d["to_ledger_version"],
            ledger_digest_before=d["ledger_digest_before"], ledger_digest_after=d["ledger_digest_after"],
            changed=d["changed"], decision_origin=d["decision_origin"], result_ledger_export=d["result_ledger_export"],
        )


@dataclass(frozen=True)
class ApplyOutcome:
    ledger: GoalLedger
    record: AppliedDecision


def _finalize_revisions(ledger: GoalLedger, preview: DecisionPreview) -> tuple:
    base_len = len(ledger.revisions)
    out = []
    for idx, r in enumerate(preview.proposed_revisions, start=1):
        out.append(replace(r, from_ledger_version=ledger.ledger_version, revision_seq=base_len + idx))
    return tuple(out)


def apply_decision(branch, subject_input, preview, ledger: GoalLedger, *,
                   profile: SubjectProfile, strategy: MotivationStrategy, templates, methods=()) -> ApplyOutcome:
    """外层核验全部绑定后显式应用一次预览结果；不产生任何分支/认知/时钟副作用。

    核验项：分支与账本 `history_ref` 一致、输入与预览对应、账本版本与内容摘要未过期、当前分支 `SubjectView`
    指纹与预览时一致、档案与策略/模板/办法配置摘要一致、决定未重复应用。无实质变化时复用原账本对象。
    """
    if not isinstance(branch, Branch):
        raise LedgerConflictError("apply_decision 的 branch 必须是真实 PR05 Branch")
    if not isinstance(ledger, GoalLedger) or not isinstance(preview, DecisionPreview):
        raise LedgerConflictError("ledger 必须是 GoalLedger 且 preview 必须是 DecisionPreview")
    if not isinstance(subject_input.__class__, type) or subject_input.__class__.__name__ != "SubjectMotivationInput":
        raise LedgerConflictError("subject_input 必须是 SubjectMotivationInput")

    bref = str(branch.history_id)
    if ledger.history_ref != bref:
        raise LedgerConflictError(f"跨分支套用拒绝：账本绑定 {ledger.history_ref!r}，目标分支 {bref!r}")
    if ledger.subject_id != preview.subject_id or subject_input.subject_id != preview.subject_id:
        raise LedgerConflictError("账本、主体输入与预览的主体不一致")
    if subject_input.profile.to_dict() != profile.to_dict():
        raise LedgerConflictError("应用时传入的档案与预览输入中的档案不一致")
    if preview.strategy_version != strategy.version:
        raise LedgerConflictError("策略版本变化，旧预览不得继续应用")
    if preview.config_digest != config_digest_of(templates, methods):
        raise LedgerConflictError("模板或已知办法配置变化，旧预览不得继续应用")
    if preview.decision_id in ledger.applied_decision_ids:
        raise DuplicateDecisionError(f"决定 {preview.decision_id} 已应用过，拒绝重复提交生效")

    if (subject_input.ledger_digest != ledger.content_digest() or
            subject_input.ledger_version != ledger.ledger_version or
            preview.ledger_digest_before != ledger.content_digest() or
            preview.ledger_version_before != ledger.ledger_version):
        raise LedgerConflictError("目标账本版本或摘要已变化，旧输入/旧提案不能重复或跨版本应用")
    if preview.subject_input_digest != subject_input.input_digest():
        raise LedgerConflictError("预览与当前主体输入摘要不符")

    current_view = branch.cognition.view_for(subject_input.subject_id)
    if current_view.fingerprint() != preview.view_fingerprint or current_view.fingerprint() != subject_input.view_fingerprint:
        raise LedgerConflictError("分支上当前 SubjectView 已变化，预览/输入绑定的视图指纹过期")

    if preview.completion == "budget-exhausted":
        # 预算未完成：只更新待办记录（不改变任何目标采纳状态或写自愿不作为）；无待办变化则账本不变
        new_pending = tuple(sorted(set(preview.pending_review_keys)))
        material_change = new_pending != tuple(ledger.pending_review_keys)
    else:
        new_pending = ()
        new_revs = _finalize_revisions(ledger, preview)
        material_change = (
            preview.proposed_entries != ledger.entries or
            preview.drives != ledger.drives or
            preview.attributions != ledger.attributions or
            bool(preview.proposed_revisions) or new_pending != tuple(ledger.pending_review_keys)
        )

    new_revs = _finalize_revisions(ledger, preview) if preview.completion == "complete" else ()
    if not material_change:
        new_ledger = ledger
        changed = False
    else:
        changed = True
        new_ledger = GoalLedger(
            subject_id=ledger.subject_id, history_ref=ledger.history_ref,
            ledger_version=ledger.ledger_version + 1,
            entries=tuple(preview.proposed_entries) if preview.completion == "complete" else ledger.entries,
            drives=tuple(preview.drives) if preview.completion == "complete" else ledger.drives,
            attributions=tuple(preview.attributions) if preview.completion == "complete" else ledger.attributions,
            revisions=tuple(ledger.revisions) + new_revs,
            applied_decision_ids=tuple(ledger.applied_decision_ids) + (preview.decision_id,),
            pending_review_keys=new_pending, last_review_perceived_time=subject_input.perceived_time,
            parent_ledger_digest=ledger.content_digest(),
            review_round_count=ledger.review_round_count + (1 if preview.completion == "complete" and preview.triggered else 0),
        )

    origin = "external_intervention" if strategy.external_intervention else "spontaneous"
    rec = AppliedDecision(
        decision_id=preview.decision_id, subject_id=ledger.subject_id, branch_history_ref=bref,
        from_ledger_version=ledger.ledger_version, to_ledger_version=new_ledger.ledger_version,
        ledger_digest_before=ledger.content_digest(), ledger_digest_after=new_ledger.content_digest(),
        changed=changed, decision_origin=origin, result_ledger_export=export_ledger(new_ledger),
    )
    return ApplyOutcome(ledger=new_ledger, record=rec)


def replay_decisions(initial_ledger: GoalLedger, records) -> GoalLedger:
    """按已应用决定记录做哈希链回放：核对每条前后摘要与版本连续性，任意篡改、漏条或换序都会失败。"""
    if not isinstance(initial_ledger, GoalLedger):
        raise MotivationLedgerError("initial_ledger 必须是 GoalLedger")
    cur = initial_ledger
    for raw in records:
        r = AppliedDecision.from_dict(raw) if isinstance(raw, dict) else raw
        if not isinstance(r, AppliedDecision):
            raise MotivationLedgerError("回放记录必须是 AppliedDecision 或其导出字典")
        if r.branch_history_ref != cur.history_ref or r.subject_id != cur.subject_id:
            raise MotivationLedgerError("回放记录属于其他主体或分支，拒绝跨链回放")
        if r.ledger_digest_before != cur.content_digest() or r.from_ledger_version != cur.ledger_version:
            raise MotivationLedgerError(f"回放哈希链在版本 {cur.ledger_version} 处断裂或记录被换序/篡改")
        nxt = load_ledger(thaw_json(r.result_ledger_export))
        if nxt.content_digest() != r.ledger_digest_after:
            raise MotivationLedgerError("回放结果快照与记录结果摘要不符")
        if r.changed:
            if nxt.parent_ledger_digest != cur.content_digest() or nxt.ledger_version != r.to_ledger_version:
                raise MotivationLedgerError("变更回放记录的父摘要或目标版本号不符")
        else:
            if nxt.content_digest() != cur.content_digest() or nxt.ledger_version != cur.ledger_version:
                raise MotivationLedgerError("未变更回放记录不得改变账本内容或版本")
        cur = nxt
    return cur


def rebind_ledger_for_branch(ledger: GoalLedger, new_branch_or_ref, *, preserve_version=True) -> GoalLedger:
    """把检查点处继承的目标账本绑定到（新）分支前缀：共享旧条目与旧修订记录，不修改原账本。"""
    ref = str(new_branch_or_ref.history_id) if isinstance(new_branch_or_ref, Branch) else str(new_branch_or_ref)
    if not ref:
        raise LedgerConflictError("重绑定的新分支标识不得为空")
    if ledger.history_ref == ref:
        return ledger
    return replace(ledger, history_ref=ref, parent_ledger_digest=ledger.content_digest())
