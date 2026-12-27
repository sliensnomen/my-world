"""面向主体（及未来决策器 / LLM）的不可变、可序列化隔离视图。

本模块**只**依赖标准库与 `simulation.Status`：不得 import Runtime、WorldState、
EffectiveWorld、认知引擎或任何后台容器。所有字段都是元组、冻结 dataclass 或不可变标量；
`to_dict()` 每次返回全新的普通 dict/list，修改序列化结果不会影响视图本身。
"""
from __future__ import annotations

import hashlib
import json
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass, field

from simulation import Status

_FORBIDDEN_JSON_KEYS = frozenset({
    "state_version", "runtime_id", "snapshot_id", "sequence", "global_sequence",
    "event_id", "actual_origin", "sender", "real_sender", "pending_count",
    "pending_messages", "deliver_at", "reasons", "proposal_digest", "card_digest",
})


class _FrozenMap(Mapping):
    """内部只读索引：底层只保存不可变元组（无 dict/list/set 可变容器），属性不可重赋值。"""

    def __init__(self, data):
        items = sorted(dict(data).items(), key=lambda kv: kv[0])
        object.__setattr__(self, "_pairs", tuple((k, v) for k, v in items))
        object.__setattr__(self, "_keys", tuple(k for k, _ in self._pairs))

    def __setattr__(self, name, value):
        raise AttributeError("只读视图索引属性不可修改")

    def __getitem__(self, key):
        i = bisect_left(self._keys, key)
        if i < len(self._keys) and self._keys[i] == key:
            return self._pairs[i][1]
        raise KeyError(key)

    def __iter__(self):
        return iter(self._keys)

    def __len__(self):
        return len(self._keys)

    def __setitem__(self, key, value):
        raise TypeError("只读视图索引不可修改")

    def __delitem__(self, key):
        raise TypeError("只读视图索引不可修改")


def _freeze(value):
    if isinstance(value, dict):
        return tuple((str(k), _freeze(value[k])) for k in sorted(value, key=str))
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(v) for v in value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value
    raise ValueError(f"视图内容不允许携带对象 {type(value).__name__}")


def _jsonable(value):
    if isinstance(value, tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, Status):
        return value.value
    return value


def _ft_key(ft):
    return (ft is not None, ft if ft is not None else 0)


def _window(items, fact_time, exclusive=True):
    if not items:
        return ()
    if fact_time is not None:
        return tuple(e for e in items if e.fact_time == fact_time)
    if not exclusive:
        return tuple(items)
    k = max(_ft_key(e.fact_time) for e in items)
    return tuple(e for e in items if _ft_key(e.fact_time) == k)


@dataclass(frozen=True)
class ReferentView:
    """主体已知的一个局部指称（可能对应客观实体，也可能只在信念里存在）。"""

    ref_id: str
    fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.ref_id, str) or not self.ref_id:
            raise ValueError("ReferentView.ref_id 必须非空")
        object.__setattr__(self, "fields", tuple(sorted(self.fields)))

    def to_dict(self) -> dict:
        return {"ref_id": self.ref_id, "fields": list(self.fields)}

    @classmethod
    def from_dict(cls, d) -> "ReferentView":
        return cls(d["ref_id"], tuple(d["fields"]))


@dataclass(frozen=True)
class EvidenceView:
    """主体可见的一条当前有效证据（不含后台真实来源与全局事件编号）。"""

    ev_id: str
    value: str
    support: bool
    fact_time: float | int | None
    obs_id: str
    origin_label: str

    def to_dict(self) -> dict:
        return {
            "ev_id": self.ev_id, "value": self.value, "support": self.support,
            "fact_time": self.fact_time, "obs_id": self.obs_id,
            "origin_label": self.origin_label,
        }

    @classmethod
    def from_dict(cls, d) -> "EvidenceView":
        return cls(d["ev_id"], d["value"], d["support"], d["fact_time"],
                   d["obs_id"], d["origin_label"])


@dataclass(frozen=True)
class BeliefGroup:
    """某个 `(axis, subject)` 上主体当前有效的信念证据集合。"""

    axis: str
    subject: str
    evidence: tuple[EvidenceView, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence", tuple(self.evidence))

    def to_dict(self) -> dict:
        return {"axis": self.axis, "subject": self.subject,
                "evidence": [e.to_dict() for e in self.evidence]}

    @classmethod
    def from_dict(cls, d) -> "BeliefGroup":
        return cls(d["axis"], d["subject"],
                   tuple(EvidenceView.from_dict(e) for e in d["evidence"]))


@dataclass(frozen=True)
class ObservationView:
    """主体可见的观察记录（本地编号、可见来源说法、可见字段内容）。"""

    obs_id: str
    observation_type: str
    learned_time: float | int | None
    fact_time: float | int | None
    origin_label: str
    content: tuple[tuple[str, object], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "content",
                         tuple((k, _freeze(v)) for k, v in self.content))

    def to_dict(self) -> dict:
        return {
            "obs_id": self.obs_id, "observation_type": self.observation_type,
            "learned_time": self.learned_time, "fact_time": self.fact_time,
            "origin_label": self.origin_label,
            "content": [[k, _jsonable(v)] for k, v in self.content],
        }

    @classmethod
    def from_dict(cls, d) -> "ObservationView":
        return cls(d["obs_id"], d["observation_type"], d["learned_time"], d["fact_time"],
                   d["origin_label"], tuple((k, v) for k, v in d["content"]))


@dataclass(frozen=True)
class MessageView:
    """主体已收到的消息回执视图（只含本地 msg_id，不含后台原始 message_id，不含待送达消息）。

    若某公文确有接收者可见的文书编号，应由消息发送方放进 `text` 等可见内容中。
    """

    msg_id: str
    claimed_sender: str | None
    sent_time: float | int
    received_time: float | int
    origin_label: str
    content: tuple[tuple[str, object], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "content",
                         tuple((k, _freeze(v)) for k, v in self.content))

    def to_dict(self) -> dict:
        return {
            "msg_id": self.msg_id, "claimed_sender": self.claimed_sender,
            "sent_time": self.sent_time, "received_time": self.received_time,
            "origin_label": self.origin_label,
            "content": [[k, _jsonable(v)] for k, v in self.content],
        }

    @classmethod
    def from_dict(cls, d) -> "MessageView":
        return cls(d["msg_id"], d["claimed_sender"], d["sent_time"],
                   d["received_time"], d["origin_label"],
                   tuple((k, v) for k, v in d["content"]))


@dataclass(frozen=True)
class RevisionView:
    """主体自身信念修正的摘要历史（旧信念痕迹保留）。"""

    rev_id: str
    learned_time: float | int | None
    reason: str
    retracted_ev_ids: tuple[str, ...]
    added_ev_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "retracted_ev_ids", tuple(self.retracted_ev_ids))
        object.__setattr__(self, "added_ev_ids", tuple(self.added_ev_ids))

    def to_dict(self) -> dict:
        return {
            "rev_id": self.rev_id, "learned_time": self.learned_time,
            "reason": self.reason, "retracted_ev_ids": list(self.retracted_ev_ids),
            "added_ev_ids": list(self.added_ev_ids),
        }

    @classmethod
    def from_dict(cls, d) -> "RevisionView":
        return cls(d["rev_id"], d["learned_time"], d["reason"],
                   tuple(d["retracted_ev_ids"]), tuple(d["added_ev_ids"]))


@dataclass(frozen=True)
class BeliefAnswer:
    """一次信念查询结果：四值状态 + 当前明确候选值 + 可见证据引用。"""

    status: Status
    value: str | None
    candidates: tuple[str, ...]
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True)
class ObjectQueryResult:
    """对象查询结果：主体未知时，无论客观存在与否都返回相同形状。"""

    ref_id: str
    known: bool
    attributes: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class SubjectView:
    """主体专用世界信息视图（未来决策器与 LLM 的唯一世界信息输入）。"""

    subject_id: str
    local_version: int
    perceived_time: float | int | None
    exclusive_axes: tuple[str, ...]
    known_referents: tuple[ReferentView, ...]
    beliefs: tuple[BeliefGroup, ...]
    observations: tuple[ObservationView, ...]
    messages: tuple[MessageView, ...]
    revisions: tuple[RevisionView, ...]
    _belief_map: _FrozenMap = field(init=False, repr=False, compare=False)
    _ref_map: _FrozenMap = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "exclusive_axes", tuple(sorted(set(self.exclusive_axes))))
        object.__setattr__(self, "known_referents",
                         tuple(sorted(self.known_referents, key=lambda r: r.ref_id)))
        object.__setattr__(self, "beliefs",
                         tuple(sorted(self.beliefs, key=lambda b: (b.axis, b.subject))))
        object.__setattr__(self, "_belief_map",
                         _FrozenMap({(b.axis, b.subject): b for b in self.beliefs}))
        object.__setattr__(self, "_ref_map",
                         _FrozenMap({r.ref_id: r for r in self.known_referents}))

    def _is_exclusive(self, axis: str) -> bool:
        return axis in self.exclusive_axes

    def _eval(self, group_items, axis: str, value: str, fact_time=None):
        win = _window(group_items, fact_time, exclusive=self._is_exclusive(axis))
        sup = tuple(e for e in win if e.support and e.value == value)
        neg = tuple(e for e in win if not e.support and e.value == value)
        if self._is_exclusive(axis):
            neg = neg + tuple(e for e in win if e.support and e.value != value)
        return Status.from_evidence(sup, neg), sup, neg, win

    def belief(self, axis: str, subject: str, value: str, *,
               fact_time=None) -> BeliefAnswer:
        group = self._belief_map.get((axis, subject))
        if group is None:
            return BeliefAnswer(Status.UNKNOWN, None, (), ())
        status, sup, neg, win = self._eval(group.evidence, axis, value, fact_time)
        true_vals = tuple(
            v for v in sorted({e.value for e in win if e.support})
            if self._eval(win, axis, v, fact_time)[0] is Status.TRUE
        )
        refs = tuple(sorted({f"{e.obs_id}@{e.origin_label}" for e in (*sup, *neg)}))
        return BeliefAnswer(status, value if status is Status.TRUE else None,
                            true_vals, refs)

    def belief_status(self, axis: str, subject: str, value: str, *,
                      fact_time=None) -> Status:
        return self.belief(axis, subject, value, fact_time=fact_time).status

    def current_value(self, axis: str, subject: str) -> str | None:
        group = self._belief_map.get((axis, subject))
        if group is None:
            return None
        win = _window(group.evidence, None, exclusive=self._is_exclusive(axis))
        true_vals = tuple(
            v for v in sorted({e.value for e in win if e.support})
            if self._eval(win, axis, v, None)[0] is Status.TRUE
        )
        return true_vals[0] if len(true_vals) == 1 else None

    def query_object(self, entity_id: str) -> ObjectQueryResult:
        ref = self._ref_map.get(entity_id)
        attrs = []
        for group in self.beliefs:
            if group.subject != entity_id:
                continue
            vals = sorted({e.value for e in group.evidence})
            for v in vals:
                st = self.belief(group.axis, entity_id, v).status
                attrs.append((group.axis, v, st.value))
        if ref is None and not attrs:
            return ObjectQueryResult(entity_id, False, ())
        fields = ref.fields if ref is not None else ()
        merged = list(attrs) + [("__referent__", f, "True") for f in fields]
        merged.sort()
        return ObjectQueryResult(entity_id, True, tuple(merged))

    def known_referent_ids(self) -> tuple[str, ...]:
        return tuple(r.ref_id for r in self.known_referents)

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id,
            "local_version": self.local_version,
            "perceived_time": self.perceived_time,
            "exclusive_axes": list(self.exclusive_axes),
            "known_referents": [r.to_dict() for r in self.known_referents],
            "beliefs": [b.to_dict() for b in self.beliefs],
            "observations": [o.to_dict() for o in self.observations],
            "messages": [m.to_dict() for m in self.messages],
            "revisions": [r.to_dict() for r in self.revisions],
        }

    @classmethod
    def from_dict(cls, data) -> "SubjectView":
        if not isinstance(data, dict):
            raise ValueError("SubjectView 文档必须是对象")
        return cls(
            subject_id=data["subject_id"], local_version=data["local_version"],
            perceived_time=data["perceived_time"],
            exclusive_axes=tuple(data["exclusive_axes"]),
            known_referents=tuple(ReferentView.from_dict(r) for r in data["known_referents"]),
            beliefs=tuple(BeliefGroup.from_dict(b) for b in data["beliefs"]),
            observations=tuple(ObservationView.from_dict(o) for o in data["observations"]),
            messages=tuple(MessageView.from_dict(m) for m in data["messages"]),
            revisions=tuple(RevisionView.from_dict(r) for r in data["revisions"]),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)

    def fingerprint(self) -> str:
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()


__all__ = [
    "SubjectView", "ReferentView", "BeliefGroup", "EvidenceView", "ObservationView",
    "MessageView", "RevisionView", "BeliefAnswer", "ObjectQueryResult",
    "_FORBIDDEN_JSON_KEYS",
]
