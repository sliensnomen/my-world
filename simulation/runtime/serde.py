"""PR 01 状态对象 ↔ 规范化 JSON 文本。

严格校验：必填键齐全、类型正确、枚举值合法；不合法抛 `SnapshotError` 并点名。

重建时**忽略派生字段**（`status` / `resolution` / `value` / `blocked_by` / `gaps` /
`interval` / `interval_conflict` / 候选 `status`），一律由结构字段重算——否则往返会被
手改过的派生值污染。未知的多余键 tolerated（向前兼容），缺的键一律拒绝。
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from simulation.evidence import (Anomaly, Attribute, Candidate, Claim, Entity, Evidence,
                                 EvidenceKind, Existence, Ordering, Unreadable, _plain)
from simulation.timeline import TimelineEntry
from simulation.world import WorldState

from .clock import checked_number
from .deltas import AXES

#: 恢复出来的状态没有世界目录；`root` 是元数据，不进内容指纹。
RESTORED_ROOT = Path("<snapshot>")


class SnapshotError(ValueError):
    """快照内容不合法（基类）。"""


class _FrozenList(tuple):
    """不可变列表：`str()` / `repr()` 与原列表一致，所以序列化文本不变。"""

    __slots__ = ()

    def __repr__(self) -> str:
        return repr(list(self))

    __str__ = __repr__


class _FrozenDict(Mapping):
    """不可变字典：`str()` / `repr()` 与原字典一致，所以序列化文本不变。"""

    __slots__ = ("_data",)

    def __init__(self, data):
        self._data = dict(data)

    def __getitem__(self, key):
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def __repr__(self) -> str:
        return repr(self._data)

    __str__ = __repr__


def _freeze(value):
    """把 JSON 值里的可变容器递归换成不可变等价物；标量原样保留。

    异常结构**不丢弃**：冻结后的 `str()` 与原结构一致，所以 PR 01 的序列化文本不变，
    残缺证据的内容照旧保留。
    """
    if isinstance(value, list):
        return _FrozenList(_freeze(item) for item in value)
    if isinstance(value, dict):
        return _FrozenDict({key: _freeze(item) for key, item in value.items()})
    return value


def _kept_value(value):
    """载荷里**直接保留**的 JSON 值（`when` / `event_kind`）。

    规范化输入的边界：这两个字段在载荷里应当已经是 PR 01 的序列化形态（标量）。若出现
    列表或字典，载入时按 PR 01 的口径（`_plain`）规范化为文本——异常证据内容照旧保留，
    但**类型在载入时就定下来**，不会等到首次序列化才变。之后再序列化是稳定的。
    """
    return _freeze(_plain(value))


def canonical_json(data) -> str:
    """规范化 JSON：键排序、紧凑分隔、非 ASCII 不转义、拒绝非有限数字。"""
    try:
        return json.dumps(data, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as e:
        raise SnapshotError(f"内容无法规范化序列化：{e}") from e


# ---- 校验小工具 -----------------------------------------------------------

def _require(data, key: str, where: str):
    if not isinstance(data, dict):
        raise SnapshotError(f"{where} 必须是对象，得到 {type(data).__name__}")
    if key not in data:
        raise SnapshotError(f"{where} 缺字段 `{key}`")
    return data[key]


def _str(value, where: str, *, allow_none: bool = False):
    if value is None and allow_none:
        return None
    if not isinstance(value, str):
        raise SnapshotError(f"{where} 必须是字符串，得到 {value!r}")
    return value


def _bool(value, where: str) -> bool:
    if not isinstance(value, bool):
        raise SnapshotError(f"{where} 必须是 bool，得到 {value!r}")
    return value


def _int(value, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SnapshotError(f"{where} 必须是整数，得到 {value!r}")
    return value


def _number_or_none(value, where: str):
    if value is None:
        return None
    try:
        return checked_number(value, f"{where} ")
    except ValueError as e:
        raise SnapshotError(str(e)) from e


def _list(value, where: str) -> list:
    if not isinstance(value, list):
        raise SnapshotError(f"{where} 必须是列表，得到 {type(value).__name__}")
    return value


def _str_tuple(value, where: str) -> tuple[str, ...]:
    return tuple(_str(item, f"{where}[{i}]")
                 for i, item in enumerate(_list(value, where)))


def _enum(value, enum_cls, where: str):
    try:
        return enum_cls(value)
    except ValueError as e:
        raise SnapshotError(f"{where} 的取值非法：{value!r}") from e


def _leg_map(value, where: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(value, dict):
        raise SnapshotError(f"{where} 必须是对象，得到 {type(value).__name__}")
    return tuple((key, _str_tuple(value[key], f"{where}.{key}")) for key in sorted(value))


# ---- 逐对象重建 -----------------------------------------------------------

def evidence_from_dict(data, where: str = "evidence") -> Evidence:
    return Evidence(
        kind=_enum(_require(data, "kind", where), EvidenceKind, f"{where}.kind"),
        card_id=_str(_require(data, "card_id", where), f"{where}.card_id", allow_none=True),
        rel=_str(_require(data, "rel", where), f"{where}.rel"),
        digest=_str(_require(data, "digest", where), f"{where}.digest"),
        card_status=_str(_require(data, "card_status", where), f"{where}.card_status",
                         allow_none=True),
        source_field=_str(_require(data, "source_field", where), f"{where}.source_field"),
        event_kind=_kept_value(_require(data, "event_kind", where)),
        when=_kept_value(_require(data, "when", where)),
        when_sort=_number_or_none(_require(data, "when_sort", where), f"{where}.when_sort"),
        ordering=_enum(_require(data, "ordering", where), Ordering, f"{where}.ordering"),
        superseded_by=_str(_require(data, "superseded_by", where), f"{where}.superseded_by",
                           allow_none=True),
    )


def _evidence_list(data, key: str, where: str) -> tuple[Evidence, ...]:
    items = _list(_require(data, key, where), f"{where}.{key}")
    return tuple(evidence_from_dict(item, f"{where}.{key}[{i}]")
                 for i, item in enumerate(items))


def candidate_from_dict(data, where: str = "candidate") -> Candidate:
    return Candidate(
        value=_str(_require(data, "value", where), f"{where}.value"),
        support=_evidence_list(data, "support", where),
        negation=_evidence_list(data, "negation", where),
        superseded=_evidence_list(data, "superseded", where),
        unorderable=_evidence_list(data, "unorderable", where),
        incomplete=_evidence_list(data, "incomplete", where),
        identity_conflict=_evidence_list(data, "identity_conflict", where),
    )


def attribute_from_dict(data, where: str = "attribute") -> Attribute:
    name = _str(_require(data, "name", where), f"{where}.name")
    if name not in AXES:
        raise SnapshotError(f"{where}.name 的取值非法：{name!r}")
    candidates_raw = _list(_require(data, "candidates", where), f"{where}.candidates")
    return Attribute(
        name=name,
        subject=_str(_require(data, "subject", where), f"{where}.subject"),
        candidates=tuple(candidate_from_dict(item, f"{where}.candidates[{i}]")
                         for i, item in enumerate(candidates_raw)),
        unordered=_evidence_list(data, "unordered", where),
        incomplete=_evidence_list(data, "incomplete", where),
        identity_conflict=_evidence_list(data, "identity_conflict", where),
        existence_conflict=_bool(_require(data, "existence_conflict", where),
                                 f"{where}.existence_conflict"),
        existence_incomplete=_bool(_require(data, "existence_incomplete", where),
                                   f"{where}.existence_incomplete"),
        existence_unordered=_bool(_require(data, "existence_unordered", where),
                                  f"{where}.existence_unordered"),
    )


def claim_from_dict(data, where: str = "claim") -> Claim:
    return Claim(
        name=_str(_require(data, "name", where), f"{where}.name"),
        support=_evidence_list(data, "support", where),
        negation=_evidence_list(data, "negation", where),
    )


def existence_from_dict(data, where: str = "existence") -> Existence:
    return Existence(
        subject=_str(_require(data, "subject", where), f"{where}.subject"),
        start=_evidence_list(data, "start", where),
        end=_evidence_list(data, "end", where),
        unordered=_evidence_list(data, "unordered", where),
        blocked=_evidence_list(data, "blocked", where),
        created=claim_from_dict(_require(data, "created", where), f"{where}.created"),
        ended=claim_from_dict(_require(data, "ended", where), f"{where}.ended"),
    )


def anomaly_from_dict(data, where: str = "anomaly") -> Anomaly:
    return Anomaly(
        kind=_str(_require(data, "kind", where), f"{where}.kind"),
        subject=_str(_require(data, "subject", where), f"{where}.subject"),
        evidence=evidence_from_dict(_require(data, "evidence", where), f"{where}.evidence"),
        detail=_str(_require(data, "detail", where), f"{where}.detail"),
    )


def entity_from_dict(data, where: str = "entity") -> Entity:
    return Entity(
        id=_str(_require(data, "id", where), f"{where}.id"),
        type=_str(_require(data, "type", where), f"{where}.type", allow_none=True),
        title=_str(_require(data, "title", where), f"{where}.title", allow_none=True),
        source=_str(_require(data, "source", where), f"{where}.source"),
        rel=_str(_require(data, "rel", where), f"{where}.rel", allow_none=True),
        digest=_str(_require(data, "digest", where), f"{where}.digest", allow_none=True),
        card_status=_str(_require(data, "card_status", where), f"{where}.card_status",
                         allow_none=True),
        superseded_by=_str(_require(data, "superseded_by", where), f"{where}.superseded_by",
                           allow_none=True),
        is_event_card=_bool(_require(data, "is_event_card", where), f"{where}.is_event_card"),
        referenced_by=_str_tuple(_require(data, "referenced_by", where),
                                 f"{where}.referenced_by"),
    )


def unreadable_from_dict(data, where: str = "unreadable") -> Unreadable:
    return Unreadable(
        rel=_str(_require(data, "rel", where), f"{where}.rel"),
        error=_str(_require(data, "error", where), f"{where}.error"),
    )


def timeline_entry_from_dict(data, where: str = "timeline") -> TimelineEntry:
    return TimelineEntry(
        card_id=_str(_require(data, "card_id", where), f"{where}.card_id", allow_none=True),
        rel=_str(_require(data, "rel", where), f"{where}.rel"),
        digest=_str(_require(data, "digest", where), f"{where}.digest"),
        card_status=_str(_require(data, "card_status", where), f"{where}.card_status",
                         allow_none=True),
        superseded_by=_str(_require(data, "superseded_by", where), f"{where}.superseded_by",
                           allow_none=True),
        event_kind=_kept_value(_require(data, "event_kind", where)),
        when=_kept_value(_require(data, "when", where)),
        when_sort=_number_or_none(_require(data, "when_sort", where), f"{where}.when_sort"),
        ordering=_enum(_require(data, "ordering", where), Ordering, f"{where}.ordering"),
        unorderable_reason=_str(_require(data, "unorderable_reason", where),
                                f"{where}.unorderable_reason", allow_none=True),
        legs=_leg_map(_require(data, "legs", where), f"{where}.legs"),
        declared=_str_tuple(_require(data, "declared", where), f"{where}.declared"),
        bad_legs=_str_tuple(_require(data, "bad_legs", where), f"{where}.bad_legs"),
        shape_errors=_str_tuple(_require(data, "shape_errors", where), f"{where}.shape_errors"),
        structural_errors=_str_tuple(_require(data, "structural_errors", where),
                                     f"{where}.structural_errors"),
        identity_conflict=_bool(_require(data, "identity_conflict", where),
                                f"{where}.identity_conflict"),
        instant_size=_int(_require(data, "instant_size", where), f"{where}.instant_size"),
        raw_legs=_leg_map(_require(data, "raw_legs", where), f"{where}.raw_legs"),
    )


def state_from_dict(data) -> WorldState:
    entities_raw = _require(data, "entities", "state")
    if not isinstance(entities_raw, dict):
        raise SnapshotError("state.entities 必须是对象")
    entities = {}
    for eid in sorted(entities_raw):
        entity = entity_from_dict(entities_raw[eid], f"state.entities[{eid}]")
        if entity.id != eid:
            raise SnapshotError(f"state.entities[{eid}] 的 id 与键不一致：{entity.id!r}")
        entities[eid] = entity

    timeline = tuple(
        timeline_entry_from_dict(item, f"state.timeline[{i}]")
        for i, item in enumerate(_list(_require(data, "timeline", "state"), "state.timeline")))

    attributes_raw = _require(data, "attributes", "state")
    if not isinstance(attributes_raw, dict):
        raise SnapshotError("state.attributes 必须是对象")
    attributes = {}
    for axis in sorted(attributes_raw):
        if axis not in AXES:
            raise SnapshotError(f"state.attributes 的轴非法：{axis!r}")
        per = attributes_raw[axis]
        if not isinstance(per, dict):
            raise SnapshotError(f"state.attributes.{axis} 必须是对象")
        for subject in sorted(per):
            attribute = attribute_from_dict(per[subject], f"state.attributes.{axis}[{subject}]")
            if attribute.name != axis or attribute.subject != subject:
                raise SnapshotError(f"state.attributes.{axis}[{subject}] 的 name/subject 与键不一致")
            attributes[(axis, subject)] = attribute

    existence_raw = _require(data, "existence", "state")
    if not isinstance(existence_raw, dict):
        raise SnapshotError("state.existence 必须是对象")
    existences = {}
    for eid in sorted(existence_raw):
        existence = existence_from_dict(existence_raw[eid], f"state.existence[{eid}]")
        if existence.subject != eid:
            raise SnapshotError(f"state.existence[{eid}] 的 subject 与键不一致")
        existences[eid] = existence

    anomalies = tuple(
        anomaly_from_dict(item, f"state.anomalies[{i}]")
        for i, item in enumerate(_list(_require(data, "anomalies", "state"), "state.anomalies")))
    unreadable = tuple(
        unreadable_from_dict(item, f"state.unreadable[{i}]")
        for i, item in enumerate(_list(_require(data, "unreadable", "state"), "state.unreadable")))
    issues = _str_tuple(_require(data, "issues", "state"), "state.issues")

    return WorldState(root=RESTORED_ROOT, entities=entities, timeline=timeline,
                      attributes=attributes, existences=existences,
                      anomalies=anomalies, unreadable=unreadable, issues=issues)


def state_to_text(state: WorldState) -> str:
    """PR 01 状态 → 规范化 JSON 文本（逻辑内容）。"""
    return canonical_json(state.to_dict())


def state_from_text(text: str) -> WorldState:
    """规范化 JSON 文本 → PR 01 状态。坏数据明确拒绝。"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SnapshotError(f"状态文本不是合法 JSON：{e}") from e
    return state_from_dict(data)
