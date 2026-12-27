"""执行记录与执行结果。

严格区分三件事：世界内事件没通过验证（`Rejected` / `Unresolved` / `Conflict`）、已经执行过
的请求（`Duplicate`）、模拟器自身出错（`Error`）。`Error` 不表示「行动失败」——只有
`Committed` 才改变正式世界。
"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.runtime.deltas import StateDelta
from simulation.runtime.serde import SnapshotError

from .conditions import ConditionResult
from .errors import ProposalError
from .identity import EventId, as_event_id
from .proposal import EventProposal
from .validation import ValidationResult

COMMITTED = "Committed"
REJECTED = "Rejected"
UNRESOLVED = "Unresolved"
CONFLICT = "Conflict"
DUPLICATE = "Duplicate"
ERROR = "Error"
RESULT_STATUSES = (COMMITTED, REJECTED, UNRESOLVED, CONFLICT, DUPLICATE, ERROR)


@dataclass(frozen=True)
class ExecutionRecord:
    """一条已提交事件的最小正式记录（谁、何时、对什么、为什么、依据与差分）。"""

    sequence: int
    event_id: EventId
    proposal: EventProposal
    proposal_digest: str
    rule_id: str
    rule_version: int
    runtime_id: str
    world_time: float | int | None
    origin: str
    conditions: tuple[ConditionResult, ...]
    reads: tuple[tuple[str, str], ...]
    before: tuple[tuple[str, str, str | None], ...]
    after: tuple[tuple[str, str, str | None], ...]
    deltas: tuple[StateDelta, ...]
    parents: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict:
        return {
            "sequence": self.sequence, "event_id": self.event_id.value,
            "proposal": self.proposal.to_dict(), "proposal_digest": self.proposal_digest,
            "rule_id": self.rule_id, "rule_version": self.rule_version,
            "runtime_id": self.runtime_id, "world_time": self.world_time,
            "origin": self.origin,
            "conditions": [c.to_dict() for c in self.conditions],
            "reads": [[a, s] for a, s in self.reads],
            "before": [[a, s, v] for a, s, v in self.before],
            "after": [[a, s, v] for a, s, v in self.after],
            "deltas": [d.to_dict() for d in self.deltas],
            "parents": list(self.parents), "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data) -> "ExecutionRecord":
        if not isinstance(data, dict):
            raise SnapshotError("执行记录必须是对象")
        keys = ("sequence", "event_id", "proposal", "proposal_digest", "rule_id", "rule_version",
                "runtime_id", "world_time", "origin", "conditions", "reads", "before", "after",
                "deltas", "parents", "reason")
        for key in keys:
            if key not in data:
                raise SnapshotError(f"执行记录缺字段 `{key}`")
        try:
            proposal = EventProposal.from_dict(data["proposal"])
            conditions = tuple(ConditionResult.from_dict(c) for c in data["conditions"])
            deltas = tuple(StateDelta.from_dict(d) for d in data["deltas"])
            record = cls(
                sequence=data["sequence"], event_id=as_event_id(data["event_id"]),
                proposal=proposal, proposal_digest=data["proposal_digest"],
                rule_id=data["rule_id"], rule_version=data["rule_version"],
                runtime_id=data["runtime_id"], world_time=data["world_time"],
                origin=data["origin"], conditions=conditions,
                reads=tuple((p[0], p[1]) for p in data["reads"]),
                before=tuple((p[0], p[1], p[2]) for p in data["before"]),
                after=tuple((p[0], p[1], p[2]) for p in data["after"]),
                deltas=deltas, parents=tuple(data["parents"]), reason=data["reason"],
            )
        except (ValueError, TypeError, IndexError, ProposalError) as e:
            raise SnapshotError(f"执行记录不合法：{e}") from e
        if proposal.digest() != record.proposal_digest:
            raise SnapshotError("执行记录里的提案与 proposal_digest 不符")
        return record


@dataclass(frozen=True)
class ExecutionResult:
    status: str
    event_id: EventId
    record: ExecutionRecord | None = None
    validation: ValidationResult | None = None
    reasons: tuple[str, ...] = ()
    duplicate_of: str | None = None

    def __post_init__(self) -> None:
        if self.status not in RESULT_STATUSES:
            raise ValueError(f"未知执行结果分类：{self.status!r}")
        object.__setattr__(self, "event_id", as_event_id(self.event_id))
        object.__setattr__(self, "reasons", tuple(self.reasons))

    def to_dict(self) -> dict:
        return {
            "status": self.status, "event_id": self.event_id.value,
            "record": None if self.record is None else self.record.to_dict(),
            "validation": None if self.validation is None else self.validation.to_dict(),
            "reasons": list(self.reasons), "duplicate_of": self.duplicate_of,
        }
