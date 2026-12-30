"""不可变目标账本容器、内容摘要与导出/载入完整性校验。"""
from __future__ import annotations

from dataclasses import dataclass, replace

from simulation import Status

from .errors import MotivationError, MotivationLedgerError
from .model import AttributionHypothesis, CommitmentRecord, DriveGap, GoalEntry, GoalSpec, RevisionRecord
from .util import digest, freeze_json, thaw_json

LEDGER_EXPORT_FORMAT = "canonlint-pr08-ledger-v1"


def _entry_from_dict(d: dict) -> GoalEntry:
    g = d["goal"]
    goal = GoalSpec(
        subject_id=g["subject_id"], goal_type=g["goal_type"], object_id=g["object_id"],
        axis=g["axis"], expected_value=g["expected_value"], deadline=g["deadline"],
        window_start=g["window_start"], window_end=g["window_end"],
        source_tags=tuple(g["source_tags"]), sources=tuple(g["sources"]),
        template_id=g["template_id"], template_version=g["template_version"],
        wording=g["wording"], priority_tag=g["priority_tag"], method_ids=tuple(g["method_ids"]),
        remedy_of_goal_id=g.get("remedy_of_goal_id"),
    )
    c = d["commitment"]
    comm = None
    if c is not None:
        comm = CommitmentRecord(
            goal_id=c["goal_id"], adopted_at=c["adopted_at"], accepted_costs=tuple(c["accepted_costs"]),
            persist_conditions=tuple(c["persist_conditions"]), suspend_conditions=tuple(c["suspend_conditions"]),
            abandon_conditions=tuple(c["abandon_conditions"]), next_review_time=c["next_review_time"],
            priority_basis=c["priority_basis"], reason_summary=tuple(c["reason_summary"]), origin=c["origin"],
        )
    return GoalEntry(
        goal=goal, state=d["state"], considered=d["considered"], entry_version=d["entry_version"],
        subjective_satisfied=Status(d["subjective_satisfied"]),
        interval_complete=d["interval_complete"], progress_status=Status(d["progress_status"]),
        end_reason=d["end_reason"], commitment=comm,
        available_method_ids=tuple(d["available_method_ids"]), method_progress=tuple(tuple(x) for x in d["method_progress"]),
        reject_reason=d.get("reject_reason"),
        satisfied_fact_time=d.get("satisfied_fact_time"), satisfied_learned_time=d.get("satisfied_learned_time"),
        satisfaction_ev_refs=tuple(d.get("satisfaction_ev_refs", ())),
    )


@dataclass(frozen=True)
class GoalLedger:
    """绑定主体与 PR05 历史前缀的不可变目标账本；所有修改只能产生新版本实例。"""

    subject_id: str
    history_ref: str
    ledger_version: int = 0
    entries: tuple = ()
    drives: tuple = ()
    attributions: tuple = ()
    revisions: tuple = ()
    applied_decision_ids: tuple = ()
    pending_review_keys: tuple = ()
    last_review_perceived_time: float | int | None = None
    parent_ledger_digest: str = ""
    review_round_count: int = 0
    world_state_digest: str = ""
    last_applied_clock_now: float | int | None = None
    restored_from_checkpoint_id: str = ""
    restored_pair_digest: str = ""
    restored_world_state_digest: str = ""
    last_decision_origin: str = ""
    review_progress: tuple = ()
    review_context_digest: str = ""
    branch_runtime_id: str = ""
    review_cache: tuple = ()

    def __post_init__(self):
        if not isinstance(self.subject_id, str) or not self.subject_id:
            raise MotivationLedgerError("ledger.subject_id 必须非空")
        if not isinstance(self.history_ref, str) or not self.history_ref:
            raise MotivationLedgerError("ledger.history_ref 必须非空")
        if isinstance(self.ledger_version, bool) or not isinstance(self.ledger_version, int) or self.ledger_version < 0:
            raise MotivationLedgerError("ledger_version 必须是非负整数")
        for coll, cls, label in ((self.entries, GoalEntry, "entries"), (self.drives, DriveGap, "drives"),
                                 (self.attributions, AttributionHypothesis, "attributions"),
                                 (self.revisions, RevisionRecord, "revisions")):
            for item in coll:
                if not isinstance(item, cls):
                    raise MotivationLedgerError(f"{label} 元素类型错误：{type(item).__name__}")
        entries = tuple(sorted(self.entries, key=lambda e: e.goal_id))
        if len({e.goal_id for e in entries}) != len(entries):
            raise MotivationLedgerError("同一账本版本内 goal_id 不得重复")
        object.__setattr__(self, "entries", entries)
        object.__setattr__(self, "drives", tuple(sorted(self.drives, key=lambda d: d.gap_id)))
        object.__setattr__(self, "attributions", tuple(sorted(self.attributions, key=lambda a: a.attrib_id)))
        object.__setattr__(self, "applied_decision_ids", tuple(sorted(set(self.applied_decision_ids))))
        object.__setattr__(self, "pending_review_keys", tuple(sorted(set(self.pending_review_keys))))
        if self.last_decision_origin not in ("", "spontaneous", "external_intervention"):
            raise MotivationLedgerError(f"非法 last_decision_origin：{self.last_decision_origin!r}")
        rp = tuple(sorted((str(k), str(v)) for k, v in self.review_progress))
        object.__setattr__(self, "review_progress", rp)
        object.__setattr__(self, "review_cache", tuple(sorted(
            (freeze_json(dict(item)) for item in self.review_cache), key=lambda d: d["goal_id"])))

    @property
    def version(self) -> int:
        return self.ledger_version

    def entry_for(self, goal_id: str) -> GoalEntry | None:
        return next((e for e in self.entries if e.goal_id == goal_id), None)

    def entries_by_state(self, state: str) -> tuple:
        return tuple(e for e in self.entries if e.state == state)

    def content_digest(self) -> str:
        return digest(self.to_dict())

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id, "history_ref": self.history_ref,
            "ledger_version": self.ledger_version,
            "entries": [e.to_dict() for e in self.entries],
            "drives": [d.to_dict() for d in self.drives],
            "attributions": [a.to_dict() for a in self.attributions],
            "revisions": [r.to_dict() for r in self.revisions],
            "applied_decision_ids": list(self.applied_decision_ids),
            "pending_review_keys": list(self.pending_review_keys),
            "last_review_perceived_time": self.last_review_perceived_time,
            "parent_ledger_digest": self.parent_ledger_digest,
            "review_round_count": self.review_round_count,
            "world_state_digest": self.world_state_digest,
            "last_applied_clock_now": self.last_applied_clock_now,
            "restored_from_checkpoint_id": self.restored_from_checkpoint_id,
            "restored_pair_digest": self.restored_pair_digest,
            "restored_world_state_digest": self.restored_world_state_digest,
            "last_decision_origin": self.last_decision_origin,
            "review_progress": [[k, v] for k, v in self.review_progress],
            "review_context_digest": self.review_context_digest,
            "branch_runtime_id": self.branch_runtime_id,
            "review_cache": thaw_json(self.review_cache),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "GoalLedger":
        if not isinstance(d, dict):
            raise MotivationLedgerError("ledger 文档必须是字典")
        required = ("subject_id", "history_ref", "ledger_version", "entries", "drives",
                    "attributions", "revisions")
        for k in required:
            if k not in d:
                raise MotivationLedgerError(f"ledger 文档缺字段 {k!r}")
        drives = tuple(
            DriveGap(
                subject_id=x["subject_id"], need_axis=x["need_axis"], beneficiary=x["beneficiary"],
                needed_state=x["needed_state"], deadline=x["deadline"], intensity=x["intensity"],
                fear_of_loss=x["fear_of_loss"], source_tags=tuple(x["source_tags"]),
                evidence_refs=tuple(x["evidence_refs"]), origin_groups=tuple(x["origin_groups"]),
                independence_status=x["independence_status"],
            ) for x in d["drives"])
        attribs = tuple(
            AttributionHypothesis(
                subject_id=x["subject_id"], effect_axis=x["effect_axis"], effect_object=x["effect_object"],
                fact_time=x["fact_time"], cause_value=x["cause_value"], modality=x["modality"],
                evidence_refs=tuple(x["evidence_refs"]), counter_refs=tuple(x["counter_refs"]),
                support_group_count=x["support_group_count"], confidence_label=x["confidence_label"],
                rival_ids=tuple(x["rival_ids"]), reconsider_after=x["reconsider_after"],
                source_tags=tuple(x["source_tags"]),
            ) for x in d["attributions"])
        revs = tuple(
            RevisionRecord(
                from_ledger_version=x["from_ledger_version"], goal_id=x["goal_id"],
                changed_layer=x["changed_layer"], reason_code=x["reason_code"],
                feedback_ref=x["feedback_ref"], before=x["before"], after=x["after"], origin=x.get("origin", ""),
                revision_seq=x["revision_seq"],
            ) for x in d["revisions"])
        try:
            return cls(
                subject_id=d["subject_id"], history_ref=d["history_ref"], ledger_version=d["ledger_version"],
                entries=tuple(_entry_from_dict(e) for e in d["entries"]), drives=drives, attributions=attribs,
                revisions=revs, applied_decision_ids=tuple(d.get("applied_decision_ids", ())),
                pending_review_keys=tuple(d.get("pending_review_keys", ())),
                last_review_perceived_time=d.get("last_review_perceived_time"),
                parent_ledger_digest=d.get("parent_ledger_digest", ""),
                review_round_count=d.get("review_round_count", 0),
                world_state_digest=d.get("world_state_digest", ""),
                last_applied_clock_now=d.get("last_applied_clock_now"),
                restored_from_checkpoint_id=d.get("restored_from_checkpoint_id", ""),
                restored_pair_digest=d.get("restored_pair_digest", ""),
                restored_world_state_digest=d.get("restored_world_state_digest", ""),
                last_decision_origin=d.get("last_decision_origin", ""),
                review_progress=tuple(tuple(x) for x in d.get("review_progress", ())),
                review_context_digest=d.get("review_context_digest", ""),
                branch_runtime_id=d.get("branch_runtime_id", ""),
                review_cache=tuple(d.get("review_cache", ())),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise MotivationLedgerError(f"ledger 文档字段非法：{e}") from e


entry_from_dict = _entry_from_dict


def initial_ledger(subject_id: str, history_ref: str) -> GoalLedger:
    return GoalLedger(subject_id=subject_id, history_ref=history_ref, ledger_version=0)


def export_ledger(ledger: GoalLedger) -> dict:
    return {
        "format": LEDGER_EXPORT_FORMAT,
        "integrity_digest": ledger.content_digest(),
        "payload": ledger.to_dict(),
    }


def load_ledger(document: dict) -> GoalLedger:
    if not isinstance(document, dict) or document.get("format") != LEDGER_EXPORT_FORMAT:
        raise MotivationLedgerError("导出文档格式标识不符，拒绝载入")
    payload = document.get("payload")
    if not isinstance(payload, dict):
        raise MotivationLedgerError("导出文档缺 payload")
    try:
        ledger = GoalLedger.from_dict(payload)
    except MotivationError as e:
        raise MotivationLedgerError(f"ledger 模型校验失败：{e}") from e
    if ledger.content_digest() != document.get("integrity_digest"):
        raise MotivationLedgerError("ledger 内容完整性摘要（integrity_digest）不符，文档被篡改或损坏")
    return ledger
