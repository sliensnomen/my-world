"""事件验证结果（ValidationResult）：四值汇总与各条件的独立结论。

四值映射（必要前提参与汇总；优先级 Both > False > Unknown > True）：

* 任一必要前提 `Both` → `conflict`（冲突阻塞）——**Both 不当 True**；
* 否则任一 `False` → `rejected`（明确违反）；
* 否则任一 `Unknown` → `unresolved`（未决）——**Unknown 不自动转 True 或 False**；
* 全部 `True` → `valid`（允许继续验证并生成效果）。
"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Status
from simulation.runtime.serde import SnapshotError

from .conditions import ConditionResult
from .identity import EventId, as_event_id

VERDICTS = ("valid", "rejected", "unresolved", "conflict")


@dataclass(frozen=True)
class ValidationResult:
    proposal_id: EventId | str
    proposal_digest: str
    rule_id: str
    rule_version: int
    conditions: tuple[ConditionResult, ...]
    verdict: str
    overall: Status | str
    state_version: int
    clock_now: float | int | None
    reasons: tuple[str, ...] = ()
    reads: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "proposal_id", as_event_id(self.proposal_id))
        object.__setattr__(self, "conditions", tuple(self.conditions))
        if not isinstance(self.overall, Status):
            object.__setattr__(self, "overall", Status(self.overall))
        object.__setattr__(self, "reasons", tuple(self.reasons))
        object.__setattr__(self, "reads", tuple(self.reads))
        expected = self.summarize(self.conditions)
        if (self.verdict, self.overall) != expected:
            raise ValueError(f"验证结果的汇总与条件不自洽：声明 ({self.verdict}, {self.overall})，"
                             f"按条件应得 {expected}")

    @staticmethod
    def summarize(conditions) -> tuple[str, Status]:
        statuses = [c.status for c in conditions if c.required]
        if Status.BOTH in statuses:
            return "conflict", Status.BOTH
        if Status.FALSE in statuses:
            return "rejected", Status.FALSE
        if Status.UNKNOWN in statuses:
            return "unresolved", Status.UNKNOWN
        return "valid", Status.TRUE

    @classmethod
    def build(cls, *, conditions, proposal_id, proposal_digest, rule_id, rule_version,
              state_version, clock_now, reasons=(), reads=()) -> "ValidationResult":
        verdict, overall = cls.summarize(conditions)
        if not reasons and verdict != "valid":
            reasons = tuple(f"{c.name}: {c.detail}" for c in conditions if c.required
                            and c.status is not Status.TRUE)
        return cls(proposal_id=proposal_id, proposal_digest=proposal_digest, rule_id=rule_id,
                   rule_version=rule_version, conditions=tuple(conditions), verdict=verdict,
                   overall=overall, state_version=state_version, clock_now=clock_now,
                   reasons=tuple(reasons), reads=tuple(reads))

    def to_dict(self) -> dict:
        return {
            "proposal_id": self.proposal_id.value,
            "proposal_digest": self.proposal_digest,
            "rule_id": self.rule_id,
            "rule_version": self.rule_version,
            "conditions": [c.to_dict() for c in self.conditions],
            "verdict": self.verdict,
            "overall": self.overall.value,
            "state_version": self.state_version,
            "clock_now": self.clock_now,
            "reasons": list(self.reasons),
            "reads": [[axis, subject] for axis, subject in self.reads],
        }

    @classmethod
    def from_dict(cls, data) -> "ValidationResult":
        if not isinstance(data, dict):
            raise SnapshotError("验证结果必须是对象")
        keys = ("proposal_id", "proposal_digest", "rule_id", "rule_version", "conditions",
                "verdict", "overall", "state_version", "clock_now", "reasons", "reads")
        for key in keys:
            if key not in data:
                raise SnapshotError(f"验证结果缺字段 `{key}`")
        try:
            return cls(
                proposal_id=data["proposal_id"], proposal_digest=data["proposal_digest"],
                rule_id=data["rule_id"], rule_version=data["rule_version"],
                conditions=tuple(ConditionResult.from_dict(c) for c in data["conditions"]),
                verdict=data["verdict"], overall=Status(data["overall"]),
                state_version=data["state_version"], clock_now=data["clock_now"],
                reasons=tuple(data["reasons"]),
                reads=tuple((pair[0], pair[1]) for pair in data["reads"]),
            )
        except ValueError as e:
            raise SnapshotError(f"验证结果不合法：{e}") from e
