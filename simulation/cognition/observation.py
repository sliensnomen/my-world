"""观察记录（后台权威记录）：主体实际获得的一条信息。

后台记录同时保存 `visible_origin`（主体可见的来源说法）与 `actual_origin`（后台审计才可见的
真实来源性质，例如伪造文书）以及客观来源引用（`source_event_id` 等）。这些后台字段不会进入
`SubjectView`。
"""
from __future__ import annotations

from dataclasses import dataclass

from .belief import BeliefClaim, UPDATE_MODES, check_time, freeze_value

OBSERVATION_TYPES = (
    "participant", "witness", "notification", "directed_message",
    "public_notice", "initial", "action_feedback",
)


@dataclass(frozen=True)
class ObservationRecord:
    """一次已发生的观察（原则上只追加；事后修正通过新证据与 RevisionRecord 记录）。"""

    seq: int
    observation_id: str
    subject_id: str
    history_ref: str
    learned_time: float | int | None
    fact_time: float | int | None
    observation_type: str
    content: tuple[tuple[str, object], ...]
    claims: tuple[BeliefClaim, ...]
    source_kind: str  # "event" | "message" | "initial" | "feedback"
    visible_origin: str
    actual_origin: str
    rule_id: str
    rule_version: int
    update_mode: str
    source_event_id: str | None = None
    source_event_digest: str | None = None
    propagation_ref: str | None = None
    correction_scope: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or not isinstance(self.seq, int) or self.seq < 1:
            raise ValueError("ObservationRecord.seq 必须是正整数")
        for name in ("observation_id", "subject_id", "history_ref", "visible_origin",
                     "actual_origin", "rule_id", "source_kind"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"ObservationRecord.{name} 必须是非空字符串")
        if self.observation_type not in OBSERVATION_TYPES:
            raise ValueError(f"未知观察类型：{self.observation_type!r}")
        if self.update_mode not in UPDATE_MODES:
            raise ValueError(f"未知观察更新模式：{self.update_mode!r}")
        if self.correction_scope is not None and self.correction_scope not in ("value", "axis_subject"):
            raise ValueError(f"ObservationRecord.correction_scope 非法：{self.correction_scope!r}")
        check_time(self.learned_time, "ObservationRecord.learned_time")
        check_time(self.fact_time, "ObservationRecord.fact_time")
        if isinstance(self.rule_version, bool) or not isinstance(self.rule_version, int) \
                or self.rule_version < 1:
            raise ValueError("ObservationRecord.rule_version 必须是正整数")
        pairs = []
        for item in tuple(self.content):
            if not isinstance(item, (tuple, list)) or len(item) != 2 \
                    or not isinstance(item[0], str) or not item[0]:
                raise ValueError(f"观察 content 项必须是 (字段名, 值)，得到 {item!r}")
            pairs.append((item[0], freeze_value(item[1])))
        names = [k for k, _ in pairs]
        if len(set(names)) != len(names):
            raise ValueError("观察 content 字段名不得重复")
        object.__setattr__(self, "content", tuple(pairs))
        claims = tuple(self.claims)
        if any(not isinstance(c, BeliefClaim) for c in claims):
            raise ValueError("ObservationRecord.claims 必须都是 BeliefClaim")
        object.__setattr__(self, "claims", claims)
        for name in ("source_event_id", "source_event_digest", "propagation_ref"):
            v = getattr(self, name)
            if v is not None and (not isinstance(v, str) or not v):
                raise ValueError(f"ObservationRecord.{name} 必须是非空字符串或 None")

    def to_dict(self) -> dict:
        return {
            "seq": self.seq, "observation_id": self.observation_id,
            "subject_id": self.subject_id, "history_ref": self.history_ref,
            "learned_time": self.learned_time, "fact_time": self.fact_time,
            "observation_type": self.observation_type,
            "content": [[k, v] for k, v in self.content],
            "claims": [c.to_dict() for c in self.claims],
            "source_kind": self.source_kind, "visible_origin": self.visible_origin,
            "actual_origin": self.actual_origin, "rule_id": self.rule_id,
            "rule_version": self.rule_version, "update_mode": self.update_mode,
            "source_event_id": self.source_event_id,
            "source_event_digest": self.source_event_digest,
            "propagation_ref": self.propagation_ref,
            "correction_scope": self.correction_scope,
        }

    @classmethod
    def from_dict(cls, data) -> "ObservationRecord":
        if not isinstance(data, dict):
            raise ValueError("ObservationRecord 必须是对象")
        keys = ("seq", "observation_id", "subject_id", "history_ref", "learned_time",
                "fact_time", "observation_type", "content", "claims", "source_kind",
                "visible_origin", "actual_origin", "rule_id", "rule_version", "update_mode",
                "source_event_id", "source_event_digest", "propagation_ref")
        for key in keys:
            if key not in data:
                raise ValueError(f"ObservationRecord 缺字段 {key}")
        return cls(
            seq=data["seq"], observation_id=data["observation_id"],
            subject_id=data["subject_id"], history_ref=data["history_ref"],
            learned_time=data["learned_time"], fact_time=data["fact_time"],
            observation_type=data["observation_type"],
            content=tuple((item[0], item[1]) for item in data["content"]),
            claims=tuple(BeliefClaim.from_dict(c) for c in data["claims"]),
            source_kind=data["source_kind"], visible_origin=data["visible_origin"],
            actual_origin=data["actual_origin"], rule_id=data["rule_id"],
            rule_version=data["rule_version"], update_mode=data["update_mode"],
            source_event_id=data["source_event_id"],
            source_event_digest=data["source_event_digest"],
            propagation_ref=data["propagation_ref"],
            correction_scope=data.get("correction_scope"),
        )


__all__ = ["ObservationRecord", "OBSERVATION_TYPES"]
