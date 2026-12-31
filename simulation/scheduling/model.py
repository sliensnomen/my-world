"""PR10 冻结配置、外部输入、唤醒理由与报告值对象（纯数据，不持有可写历史对象或调用业务逻辑）。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from simulation.cognition.belief import UPDATE_MODES, BeliefClaim
from simulation.planning.model import digest, freeze_strict, thaw

from .errors import SchedulingInputError

INPUT_KINDS = ("time_signal", "message", "reschedule")

STOP_REASONS = (
    "horizon_reached", "quiescent", "budget_exhausted", "same_time_limit",
    "delivery_blocked", "reconciliation_required",
)


def _check_time_value(value, label: str):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SchedulingInputError(f"字段 {label} 必须是有限数值时间（拒绝布尔值/NaN/inf/None）：{value!r}")
    return value


def _check_nonneg_int(value, label: str):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SchedulingInputError(f"字段 {label} 必须是非负整数（拒绝布尔值）：{value!r}")
    return value


def _nonempty_str(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise SchedulingInputError(f"字段 {label} 必须是非空字符串：{value!r}")
    return value


def _norm_claims(claims) -> tuple:
    out = []
    for c in claims:
        if isinstance(c, BeliefClaim):
            item = (c.axis, c.subject, c.value, c.negate, c.fact_time)
        elif isinstance(c, (tuple, list)) and len(c) in (4, 5):
            item = (c[0], c[1], c[2], c[3], (c[4] if len(c) == 5 else None))
        else:
            raise SchedulingInputError(f"字段 claims 项必须是 BeliefClaim 或 4/5 元组：{c!r}")
        axis, subj, val, neg, ft = item
        _nonempty_str(axis, "claim.axis")
        _nonempty_str(subj, "claim.subject")
        if not isinstance(val, str) or not val:
            raise SchedulingInputError(f"字段 claim.value 必须是非空字符串：{val!r}")
        if not isinstance(neg, bool):
            raise SchedulingInputError(f"字段 claim.negate 必须是布尔值：{neg!r}")
        if ft is not None:
            _check_time_value(ft, "claim.fact_time")
        out.append((axis, subj, val, neg, ft))
    return tuple(out)


@dataclass(frozen=True)
class ExternalInput:
    """声明式外部输入：报时（time_signal）、消息（message）或尚未投递项改期（reschedule）。"""

    input_id: str
    kind: str
    at: float | int
    source: str
    source_seq: int = 0
    to: tuple = ()
    sender: str | None = None
    receiver: str | None = None
    claims: tuple = ()
    update_mode: str = "accept"
    deliver_at: float | int | None = None
    target: str | None = None
    new_due: float | int | None = None
    text: str | None = None

    def __post_init__(self):
        _nonempty_str(self.input_id, "input_id")
        _nonempty_str(self.source, "source")
        if self.kind not in INPUT_KINDS:
            raise SchedulingInputError(f"字段 input.kind 非法：{self.kind!r}（允许 {INPUT_KINDS}）")
        _check_time_value(self.at, "input.at")
        _check_nonneg_int(self.source_seq, "input.source_seq")
        if self.update_mode not in UPDATE_MODES:
            raise SchedulingInputError(f"字段 input.update_mode 非法：{self.update_mode!r}")
        if self.text is not None and not isinstance(self.text, str):
            raise SchedulingInputError(f"字段 input.text 必须是字符串或 None：{self.text!r}")

        if self.kind == "time_signal":
            to_t = tuple(self.to)
            if not to_t or any(not isinstance(x, str) or not x for x in to_t) or len(set(to_t)) != len(to_t):
                raise SchedulingInputError(f"字段 time_signal.to 必须是非空且不重复的接收者元组：{to_t!r}")
            object.__setattr__(self, "to", to_t)
            if self.sender is not None:
                _nonempty_str(self.sender, "time_signal.sender")
            if self.receiver is not None or self.claims or self.target is not None or self.new_due is not None:
                raise SchedulingInputError("time_signal 不接受 receiver/claims/target/new_due 字段")
            if self.deliver_at is not None and self.deliver_at != self.at:
                raise SchedulingInputError("time_signal 的 deliver_at 若给出必须等于 at")
            object.__setattr__(self, "deliver_at", self.at)
            object.__setattr__(self, "claims", ())
        elif self.kind == "message":
            _nonempty_str(self.receiver, "message.receiver")
            _nonempty_str(self.sender, "message.sender")
            cl = _norm_claims(self.claims)
            if not cl:
                raise SchedulingInputError("字段 message.claims 必须非空（禁止无主张空消息）")
            object.__setattr__(self, "claims", cl)
            da = self.at if self.deliver_at is None else self.deliver_at
            _check_time_value(da, "message.deliver_at")
            if da < self.at:
                raise SchedulingInputError(f"message.deliver_at={da} 不得早于受理时间 at={self.at}")
            object.__setattr__(self, "deliver_at", da)
            if self.to or self.target is not None or self.new_due is not None:
                raise SchedulingInputError("message 不接受 to/target/new_due 字段")
        else:
            _nonempty_str(self.target, "reschedule.target")
            if self.new_due is None:
                raise SchedulingInputError("reschedule.new_due 不能为空")
            _check_time_value(self.new_due, "reschedule.new_due")
            if self.new_due < self.at:
                raise SchedulingInputError(
                    f"字段 reschedule_new_due_before_at 改期新时间 new_due={self.new_due} 不得早于声明时间 at={self.at}")
            if self.to or self.claims or self.receiver is not None or self.deliver_at is not None:
                raise SchedulingInputError("reschedule 不接受 to/claims/receiver/deliver_at 字段")

    @classmethod
    def time_signal(cls, input_id, at, to, *, source="public-time", source_seq=0, sender=None) -> "ExternalInput":
        return cls(input_id=input_id, kind="time_signal", at=at, source=source, source_seq=source_seq,
                   to=tuple(to), sender=sender)

    @classmethod
    def message(cls, input_id, at, receiver, sender, claims, *, source="external", source_seq=0,
                deliver_at=None, update_mode="accept", text=None) -> "ExternalInput":
        return cls(input_id=input_id, kind="message", at=at, source=source, source_seq=source_seq,
                   receiver=receiver, sender=sender, claims=tuple(claims), update_mode=update_mode,
                   deliver_at=deliver_at, text=text)

    @classmethod
    def reschedule(cls, input_id, at, target, new_due, *, source="external", source_seq=0) -> "ExternalInput":
        return cls(input_id=input_id, kind="reschedule", at=at, source=source, source_seq=source_seq,
                   target=target, new_due=new_due)

    def to_dict(self) -> dict:
        return {
            "input_id": self.input_id, "kind": self.kind, "at": self.at, "source": self.source,
            "source_seq": self.source_seq, "to": list(self.to), "sender": self.sender,
            "receiver": self.receiver, "claims": [list(c) for c in self.claims],
            "update_mode": self.update_mode, "deliver_at": self.deliver_at,
            "target": self.target, "new_due": self.new_due, "text": self.text,
        }

    @classmethod
    def from_dict(cls, data) -> "ExternalInput":
        if not isinstance(data, dict):
            raise SchedulingInputError(f"ExternalInput.from_dict 需要字典，得到 {type(data).__name__}")
        known = {
            "input_id", "kind", "at", "source", "source_seq", "to", "sender", "receiver",
            "claims", "update_mode", "deliver_at", "target", "new_due", "text",
        }
        extra = set(data) - known
        if extra:
            raise SchedulingInputError(f"ExternalInput 未知字段：{sorted(extra)}")
        missing = {"input_id", "kind", "at", "source"} - set(data)
        if missing:
            raise SchedulingInputError(f"ExternalInput 缺少必需字段：{sorted(missing)}")
        kw = dict(data)
        kw["to"] = tuple(kw.get("to", ()) or ())
        kw["claims"] = tuple(kw.get("claims", ()) or ())
        return cls(**kw)

    def content_digest(self) -> str:
        return digest(self.to_dict())


@dataclass(frozen=True)
class RunnerConfig:
    """调度器静态配置：包装 PR09 SessionConfig 与显式席位/决策者/同刻安全上限。"""

    session_config: object
    seats: tuple
    decision_subjects: tuple | None = None
    max_same_time_rounds: int = 32
    signal_sender: str | None = None

    def __post_init__(self):
        from simulation.planning import SessionConfig
        if not isinstance(self.session_config, SessionConfig):
            raise SchedulingInputError(f"字段 config.session_config 必须是 PR09 SessionConfig，得到 {type(self.session_config).__name__}")
        seats = tuple(self.seats)
        prof_ids = {p.subject_id for p in self.session_config.profiles}
        if not seats or any(not isinstance(x, str) or not x for x in seats) or len(set(seats)) != len(seats):
            raise SchedulingInputError(f"字段 config.seats 必须是非空且不重复的席位元组：{seats!r}")
        bad_seats = sorted(set(seats) - prof_ids)
        if bad_seats:
            raise SchedulingInputError(f"字段 config.seats 含非 PR09 配置主体：{bad_seats}")
        object.__setattr__(self, "seats", seats)
        dec = seats if self.decision_subjects is None else tuple(self.decision_subjects)
        if (not dec or any(not isinstance(x, str) or not x for x in dec) or len(set(dec)) != len(dec)
                or not set(dec).issubset(set(seats))):
            raise SchedulingInputError(f"字段 config.decision_subjects 必须是席位非空不重复子集：{dec!r}")
        object.__setattr__(self, "decision_subjects", dec)
        if (isinstance(self.max_same_time_rounds, bool) or not isinstance(self.max_same_time_rounds, int)
                or self.max_same_time_rounds < 1):
            raise SchedulingInputError(f"字段 config.max_same_time_rounds 必须是正整数：{self.max_same_time_rounds!r}")
        if self.signal_sender is not None:
            _nonempty_str(self.signal_sender, "config.signal_sender")

    def pure_dict(self) -> dict:
        return {
            "seats": list(self.seats), "decision_subjects": list(self.decision_subjects),
            "max_same_time_rounds": self.max_same_time_rounds, "signal_sender": self.signal_sender,
        }

    def semantic_digest(self, session_config_digest: str | None = None) -> str:
        if session_config_digest is None:
            from simulation.planning.checkpoint import config_semantic_digest
            session_config_digest = config_semantic_digest(self.session_config)
        return digest({"runner_config": self.pure_dict(), "session_config_digest": session_config_digest})

    def to_dict(self) -> dict:
        from simulation.planning.checkpoint import config_semantic_digest
        return {
            **self.pure_dict(),
            "session_config_digest": config_semantic_digest(self.session_config),
        }


@dataclass(frozen=True)
class WakeReason:
    """一条唤醒依据：只说明为何需要给某主体一次回合机会，并携带来源引用。"""

    reason_id: str
    kind: str
    subject_id: str
    at: float | int
    refs: tuple = ()

    def __post_init__(self):
        _nonempty_str(self.reason_id, "reason_id")
        _nonempty_str(self.kind, "reason.kind")
        _nonempty_str(self.subject_id, "reason.subject_id")
        _check_time_value(self.at, "reason.at")
        refs = tuple(self.refs)
        if any(not isinstance(r, str) or not r for r in refs):
            raise SchedulingInputError(f"字段 reason.refs 必须是非空字符串元组：{refs!r}")
        object.__setattr__(self, "refs", refs)

    def to_dict(self) -> dict:
        return {"reason_id": self.reason_id, "kind": self.kind, "subject_id": self.subject_id,
                "at": self.at, "refs": list(self.refs)}


@dataclass(frozen=True)
class MergedWake:
    """同一主体同轮合并后的唤醒依据（只读纯数据）。"""

    subject_id: str
    kinds: tuple
    refs: tuple
    reason_ids: tuple

    def __post_init__(self):
        object.__setattr__(self, "kinds", tuple(self.kinds))
        object.__setattr__(self, "refs", tuple(self.refs))
        object.__setattr__(self, "reason_ids", tuple(self.reason_ids))


@dataclass(frozen=True)
class TimeChoice:
    target_time: float | int | None
    advance_to: float | int | None
    reason: str


def _deep_freeze_dict(d: dict):
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out[k] = _deep_freeze_dict(v)
        elif isinstance(v, (list, tuple)):
            out[k] = tuple(_deep_freeze_dict(x) if isinstance(x, dict) else x for x in v)
        else:
            out[k] = v
    from types import MappingProxyType
    return MappingProxyType(out)


@dataclass(frozen=True)
class RunReport:
    """单次 run_until/step 的只读报告：核心进度摘要 + 研究者与主体两份分离视图。"""

    stop_reason: str
    now: float | int
    next_due: float | int | None
    phase: str
    pending_count: int
    work_used: int
    work_limit: int
    counts: dict = field(default_factory=dict)
    audit_refs: tuple = ()
    researcher: dict = field(default_factory=dict)
    subjects: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.stop_reason not in STOP_REASONS:
            raise SchedulingInputError(f"非法 stop_reason：{self.stop_reason!r}")
        _check_time_value(self.now, "report.now")
        if self.next_due is not None:
            _check_time_value(self.next_due, "report.next_due")
        _nonempty_str(self.phase, "report.phase")
        for nm in ("pending_count", "work_used", "work_limit"):
            _check_nonneg_int(getattr(self, nm), f"report.{nm}")
        object.__setattr__(self, "counts", _deep_freeze_dict(dict(self.counts)))
        object.__setattr__(self, "researcher", _deep_freeze_dict(dict(self.researcher)))
        obj_subj = {}
        for sid, payload in self.subjects.items():
            obj_subj[sid] = _deep_freeze_dict(dict(payload)) if isinstance(payload, dict) else payload
        from types import MappingProxyType
        object.__setattr__(self, "subjects", MappingProxyType(obj_subj))
        object.__setattr__(self, "audit_refs", tuple(self.audit_refs))

    def to_dict(self) -> dict:
        return thaw({"stop_reason": self.stop_reason, "now": self.now, "next_due": self.next_due,
                     "phase": self.phase, "pending_count": self.pending_count, "work_used": self.work_used,
                     "work_limit": self.work_limit, "counts": self.counts, "audit_refs": list(self.audit_refs),
                     "researcher": self.researcher, "subjects": self.subjects})

    @classmethod
    def from_dict(cls, data) -> "RunReport":
        return cls(**dict(data))
