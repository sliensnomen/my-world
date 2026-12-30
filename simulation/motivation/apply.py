"""显式应用决定与版本账本链式回放（后台层）：只改本模块 GoalLedger，绝不写 PR03/04/05 正式状态。"""
from __future__ import annotations

from dataclasses import dataclass, fields as dc_fields, replace

from simulation.history import Branch

from .binding import branch_world_state_digest
from .engine import (DecisionPreview, config_digest_of, preview_decision,
                     preview_kwargs_from_context, strategy_digest_of)
from .errors import DuplicateDecisionError, LedgerConflictError, MotivationError, MotivationLedgerError
from .ledger import GoalLedger, export_ledger, load_ledger
from .model import SubjectProfile, MotivationStrategy
from .util import canon, digest, freeze_json, thaw_json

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
    record_digest: str = ""

    def __post_init__(self):
        object.__setattr__(self, "result_ledger_export", freeze_json(thaw_json(self.result_ledger_export)))
        if self.decision_origin not in ("spontaneous", "external_intervention"):
            raise MotivationLedgerError(f"非法 decision_origin：{self.decision_origin!r}")
        if not isinstance(self.changed, bool):
            raise MotivationLedgerError("changed 必须是布尔值")
        expected = self.compute_digest()
        if self.record_digest and self.record_digest != expected:
            raise MotivationLedgerError("AppliedDecision 记录摘要 record_digest 与内容不符（记录被篡改）")
        object.__setattr__(self, "record_digest", expected)

    def _core(self) -> dict:
        return {
            "format": APPLIED_RECORD_FORMAT, "decision_id": self.decision_id,
            "subject_id": self.subject_id, "branch_history_ref": self.branch_history_ref,
            "from_ledger_version": self.from_ledger_version, "to_ledger_version": self.to_ledger_version,
            "ledger_digest_before": self.ledger_digest_before, "ledger_digest_after": self.ledger_digest_after,
            "changed": self.changed, "decision_origin": self.decision_origin,
            "result_ledger_export": thaw_json(self.result_ledger_export),
        }

    def compute_digest(self) -> str:
        return digest(self._core())

    def to_dict(self) -> dict:
        return {**self._core(), "record_digest": self.record_digest}

    @classmethod
    def from_dict(cls, d: dict) -> "AppliedDecision":
        if not isinstance(d, dict) or d.get("format") != APPLIED_RECORD_FORMAT:
            raise MotivationLedgerError("AppliedDecision 导出格式不符")
        return cls(
            decision_id=d["decision_id"], subject_id=d["subject_id"], branch_history_ref=d["branch_history_ref"],
            from_ledger_version=d["from_ledger_version"], to_ledger_version=d["to_ledger_version"],
            ledger_digest_before=d["ledger_digest_before"], ledger_digest_after=d["ledger_digest_after"],
            changed=d["changed"], decision_origin=d["decision_origin"], result_ledger_export=d["result_ledger_export"],
            record_digest=d.get("record_digest", ""),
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

    除绑定核对外，按 `subject_input`、`strategy`、`templates`、`methods` 与预览上下文重算一次纯预览，
    要求完整输出与 `preview` 逐字段一致；冻结或只读分支拒绝正式应用。
    """
    if not isinstance(branch, Branch):
        raise LedgerConflictError("apply_decision 的 branch 必须是真实 PR05 Branch")
    if branch.read_only:
        raise LedgerConflictError(f"分支 {branch.history_id} 为只读分支，拒绝正式应用决定（可只读预览/验证）")
    if branch.lifecycle != "active":
        raise LedgerConflictError(f"分支 {branch.history_id} 生命周期为 {branch.lifecycle}，冻结/归档分支拒绝正式应用决定")
    if not isinstance(ledger, GoalLedger) or not isinstance(preview, DecisionPreview):
        raise LedgerConflictError("ledger 必须是 GoalLedger 且 preview 必须是 DecisionPreview")
    if not isinstance(subject_input.__class__, type) or subject_input.__class__.__name__ != "SubjectMotivationInput":
        raise LedgerConflictError("subject_input 必须是 SubjectMotivationInput")

    bref = str(branch.history_id)
    branch_rt = str(branch.runtime.runtime_id)
    if ledger.branch_runtime_id and ledger.branch_runtime_id != branch_rt:
        raise LedgerConflictError(
            f"账本生产分支实例（branch_runtime_id）与目标分支运行时不一致：手工重绑定或异源账本未经配套核验恢复，拒绝正式应用")
    if canon(subject_input.prior_goals) != canon([e.to_dict() for e in ledger.entries]):
        raise LedgerConflictError("主体输入 prior_goals 与真实账本 entries 不一致，拒绝用替换的既有目标应用")
    if (tuple(subject_input.review_progress) != tuple(ledger.review_progress) or
            subject_input.review_context_digest != ledger.review_context_digest or
            canon(subject_input.review_cache) != canon(ledger.review_cache)):
        raise LedgerConflictError("主体输入审议进度（review_progress/review_context_digest）与真实账本不一致，拒绝提交")
    view_check = subject_input.subject_view()
    if (view_check.subject_id != subject_input.subject_id or
            canon(view_check.to_dict()) != canon(thaw_json(subject_input.view_payload)) or
            view_check.fingerprint() != subject_input.view_fingerprint):
        raise LedgerConflictError("主体输入 view_payload 与 view_fingerprint/subject_id 不自洽，拒绝篡改视图载荷")
    if ledger.history_ref != bref:
        raise LedgerConflictError(f"跨分支套用拒绝：账本绑定 {ledger.history_ref!r}，目标分支 {bref!r}")
    if ledger.subject_id != preview.subject_id or subject_input.subject_id != preview.subject_id:
        raise LedgerConflictError("账本、主体输入与预览的主体不一致")
    if subject_input.profile.to_dict() != profile.to_dict():
        raise LedgerConflictError("应用时传入的档案与预览输入中的档案不一致")
    if preview.strategy_version != strategy.version or not preview.strategy_digest or \
            preview.strategy_digest != strategy_digest_of(strategy):
        raise LedgerConflictError("策略版本或完整策略内容（含 failure_policy/external_intervention 等）与预览时不一致")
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

    # 按绑定的输入、策略、模板、办法和已记录预览上下文重算纯预览，核对决定与待写入内容完全一致
    recomputed = preview_decision(
        subject_input, strategy=strategy, templates=templates, methods=methods,
        **preview_kwargs_from_context(preview.preview_context))
    if recomputed.to_dict() != preview.to_dict():
        raise LedgerConflictError("预览结果与按绑定输入/策略/方法/反馈重算的完整预览不一致，拒绝被篡改或拼接的预览输出")

    origin = preview.decision_origin

    new_review_progress = tuple(preview.review_progress)
    new_review_ctx = preview.review_context_digest
    new_review_cache = tuple(thaw_json(preview.review_cache))
    if preview.completion == "budget-exhausted":
        marker_ids_in_p = {e.goal_id for e in preview.proposed_entries if e.end_reason == "satisfaction_basis_invalidated_pending_review"}
        new_pending = tuple(sorted(set(preview.pending_review_keys) | marker_ids_in_p))
        if not new_review_progress:
            new_review_ctx = ""
            new_review_cache = ()  # 无已审候选时同步清空缓存与上下文标记，保持 R8 逐项对账一致
        material_change = (new_pending != tuple(ledger.pending_review_keys) or
                           new_review_progress != tuple(ledger.review_progress) or
                           new_review_ctx != ledger.review_context_digest or
                           canon(new_review_cache) != canon(ledger.review_cache) or
                           preview.proposed_entries != ledger.entries or
                           bool(preview.proposed_revisions))
    else:
        new_pending = ()
        material_change = (
            new_review_progress != tuple(ledger.review_progress) or
            new_review_ctx != ledger.review_context_digest or
            canon(new_review_cache) != canon(ledger.review_cache) or
            preview.proposed_entries != ledger.entries or
            preview.drives != ledger.drives or
            preview.attributions != ledger.attributions or
            bool(preview.proposed_revisions) or new_pending != tuple(ledger.pending_review_keys)
        )

    new_revs = _finalize_revisions(ledger, preview) if (preview.completion == "complete" or preview.proposed_revisions) else ()
    if not material_change:
        new_ledger = ledger
        changed = False
    else:
        changed = True
        new_ledger = GoalLedger(
            subject_id=ledger.subject_id, history_ref=ledger.history_ref,
            ledger_version=ledger.ledger_version + 1,
            entries=tuple(preview.proposed_entries),
            drives=tuple(preview.drives) if preview.completion == "complete" else ledger.drives,
            attributions=tuple(preview.attributions) if preview.completion == "complete" else ledger.attributions,
            revisions=tuple(ledger.revisions) + new_revs,
            applied_decision_ids=tuple(ledger.applied_decision_ids) + (preview.decision_id,),
            pending_review_keys=new_pending, last_review_perceived_time=subject_input.perceived_time,
            review_progress=new_review_progress, review_context_digest=new_review_ctx,
            review_cache=new_review_cache,
            parent_ledger_digest=ledger.content_digest(),
            review_round_count=ledger.review_round_count + (1 if preview.completion == "complete" and preview.triggered else 0),
            world_state_digest=branch_world_state_digest(branch),
            last_applied_clock_now=branch.runtime.clock().now,
            restored_from_checkpoint_id="", restored_pair_digest="", restored_world_state_digest="",
            last_decision_origin=origin, branch_runtime_id=branch_rt,
        )

    rec = AppliedDecision(
        decision_id=preview.decision_id, subject_id=ledger.subject_id, branch_history_ref=bref,
        from_ledger_version=ledger.ledger_version, to_ledger_version=new_ledger.ledger_version,
        ledger_digest_before=ledger.content_digest(), ledger_digest_after=new_ledger.content_digest(),
        changed=changed, decision_origin=origin, result_ledger_export=export_ledger(new_ledger),
    )
    return ApplyOutcome(ledger=new_ledger, record=rec)


def replay_decisions(initial_ledger: GoalLedger, records) -> GoalLedger:
    """按已应用决定记录做哈希链回放：核对记录自身摘要、决定 ID、来源、前后版本与结果账本内容互相对应。"""
    if not isinstance(initial_ledger, GoalLedger):
        raise MotivationLedgerError("initial_ledger 必须是 GoalLedger")
    cur = initial_ledger
    for raw in records:
        r = AppliedDecision.from_dict(raw) if isinstance(raw, dict) else raw
        if not isinstance(r, AppliedDecision):
            raise MotivationLedgerError("回放记录必须是 AppliedDecision 或其导出字典")
        if r.record_digest != r.compute_digest():
            raise MotivationLedgerError("回放记录 record_digest 与内容不符，记录被篡改")
        if r.branch_history_ref != cur.history_ref or r.subject_id != cur.subject_id:
            raise MotivationLedgerError("回放记录属于其他主体或分支，拒绝跨链回放")
        if r.decision_origin not in ("spontaneous", "external_intervention") or not r.decision_id:
            raise MotivationLedgerError("回放记录 decision_origin 或 decision_id 非法")
        if r.ledger_digest_before != cur.content_digest() or r.from_ledger_version != cur.ledger_version:
            raise MotivationLedgerError(f"回放哈希链在版本 {cur.ledger_version} 处断裂或记录被换序/篡改")
        expected_to_ver = cur.ledger_version + (1 if r.changed else 0)
        if r.to_ledger_version != expected_to_ver:
            raise MotivationLedgerError("回放记录 to_ledger_version 与 changed 标志的递增关系不符")
        nxt = load_ledger(thaw_json(r.result_ledger_export))
        if nxt.content_digest() != r.ledger_digest_after or nxt.ledger_version != r.to_ledger_version:
            raise MotivationLedgerError("回放结果快照与记录结果摘要或目标版本不符")
        if r.changed:
            if nxt.parent_ledger_digest != cur.content_digest() or nxt.ledger_version != r.to_ledger_version:
                raise MotivationLedgerError("变更回放记录的父摘要或目标版本号不符")
            if r.decision_id not in nxt.applied_decision_ids or r.decision_id in cur.applied_decision_ids:
                raise MotivationLedgerError("回放决定 ID 与结果账本 applied_decision_ids 不对应（替换决定 ID 被拒）")
            if nxt.last_decision_origin != r.decision_origin:
                raise MotivationLedgerError("回放记录 decision_origin 与结果账本记录的 last_decision_origin 不符")
        else:
            if nxt.content_digest() != cur.content_digest() or nxt.ledger_version != cur.ledger_version:
                raise MotivationLedgerError("未变更回放记录不得改变账本内容或版本")
        cur = nxt
    return cur


def rebind_ledger_for_branch(ledger: GoalLedger, new_branch_or_ref, *, preserve_version=True) -> GoalLedger:
    """工作账本的手动跨支重绑定：只改工作副本 `history_ref` 并清除恢复标记，不赋予已核验恢复身份。"""
    ref = str(new_branch_or_ref.history_id) if isinstance(new_branch_or_ref, Branch) else str(new_branch_or_ref)
    if not ref:
        raise LedgerConflictError("重绑定的新分支标识不得为空")
    if ledger.history_ref == ref and not ledger.restored_from_checkpoint_id:
        return ledger
    return replace(ledger, history_ref=ref, parent_ledger_digest=ledger.content_digest(),
                   restored_from_checkpoint_id="",
                   restored_pair_digest="", restored_world_state_digest="")
