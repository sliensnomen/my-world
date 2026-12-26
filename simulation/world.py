"""WorldState：只读世界状态的查询入口与确定性序列化。

`to_dict()` 不含根目录路径——同一份世界换目录加载必须得到逐字节相同的结果。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import ledger as event_ledger
import store

from .evidence import (Anomaly, Attribute, Entity, EvidenceKind, Existence,
                       Unreadable)
from .state import AXES, fold
from .timeline import (CardRef, TimelineEntry, build_cards, read_timeline,
                       same_instant_peers)


@dataclass(frozen=True)
class WorldState:
    root: Path
    entities: dict[str, Entity]
    timeline: tuple[TimelineEntry, ...]
    attributes: dict[tuple[str, str], Attribute]
    existences: dict[str, Existence]
    anomalies: tuple[Anomaly, ...]
    unreadable: tuple[Unreadable, ...]
    issues: tuple[str, ...]

    def _require(self, subject: str) -> None:
        if subject not in self.entities:
            raise KeyError(f"世界里没有这个 id：{subject!r}"
                           "（既没有卡片，也没有被任何事件或断言引用）")

    def _attribute(self, axis: str, subject: str) -> Attribute:
        self._require(subject)
        found = self.attributes.get((axis, subject))
        return found if found is not None else Attribute(axis, subject)

    def holder(self, subject: str) -> Attribute:
        return self._attribute("holder", subject)

    def custodian(self, subject: str) -> Attribute:
        return self._attribute("custodian", subject)

    def location(self, subject: str) -> Attribute:
        return self._attribute("location", subject)

    def existence(self, subject: str) -> Existence:
        self._require(subject)
        found = self.existences.get(subject)
        return found if found is not None else Existence(subject)

    def same_instant_peers(self, card_id: str) -> tuple[str, ...]:
        """与该事件同刻（when_sort 相同）的其它可定序事件 id，按需计算。"""
        return same_instant_peers(self.timeline, card_id)

    def to_dict(self) -> dict:
        return {
            "entities": {eid: self.entities[eid].to_dict()
                         for eid in sorted(self.entities)},
            "timeline": [entry.to_dict() for entry in self.timeline],
            "attributes": {
                axis: {subject: self.attributes[(axis, subject)].to_dict()
                       for subject in sorted(s for (a, s) in self.attributes if a == axis)}
                for axis in sorted(AXES)
            },
            "existence": {eid: self.existences[eid].to_dict()
                          for eid in sorted(self.existences)},
            "anomalies": [a.to_dict() for a in self.anomalies],
            "unreadable": [u.to_dict() for u in self.unreadable],
            "issues": list(self.issues),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2)


def _build_entities(index, cards: dict[str, CardRef],
                    timeline: tuple[TimelineEntry, ...],
                    attributes: dict[tuple[str, str], Attribute]) -> dict[str, Entity]:
    entities: dict[str, Entity] = {}
    for eid in sorted(index):
        entry = index[eid]
        card = cards[entry.rel]
        type_ = entry.meta.get("type")
        title = entry.meta.get("title")
        entities[eid] = Entity(
            id=eid,
            type=type_ if isinstance(type_, str) else None,
            title=title if isinstance(title, str) else None,
            source="card",
            rel=card.rel,
            digest=card.digest,
            card_status=card.card_status,
            superseded_by=card.superseded_by,
            is_event_card=event_ledger.is_event_card(entry),
        )
    references: dict[str, set[str]] = {}
    for entry in timeline:
        me = entry.card_id or entry.rel
        for _name, ids in entry.legs:
            for target in ids:
                references.setdefault(target, set()).add(me)
    for (axis, subject), attribute in attributes.items():
        for candidate in attribute.candidates:
            for ev in (candidate.support + candidate.negation
                       + candidate.superseded + candidate.unorderable):
                if ev.kind is EvidenceKind.ASSERTION:
                    references.setdefault(subject, set()).add(ev.card_id or ev.rel)
    for target in sorted(references):
        if target in entities:
            continue
        entities[target] = Entity(id=target, type=None, title=None, source="reference",
                                  referenced_by=tuple(sorted(references[target])))
    return entities


def load_world_state(root) -> WorldState:
    """读一个世界目录，返回只读状态。全程不写任何文件。"""
    root = Path(root)
    if not store.looks_like_world(root):
        raise ValueError(f"{root} 不像一个世界仓库（既没有 entries/ 等条目目录，"
                         "根目录里也没有带 frontmatter 的条目卡）")
    entries, index, shape_issues = store.collect(root)
    cards = build_cards(entries)
    timeline = read_timeline(entries, cards)
    attributes, existences, anomalies = fold(index, cards, timeline)
    entities = _build_entities(index, cards, timeline, attributes)
    unreadable = tuple(sorted(
        (Unreadable(entry.rel, entry.parse_error or "缺 id")
         for entry in entries if entry.parse_error or not entry.id),
        key=lambda item: item.rel))
    issues = tuple(sorted(f"{issue.rule} {issue.rel}: {issue.message}"
                          for issue in shape_issues))
    return WorldState(root=root, entities=entities, timeline=timeline,
                      attributes=attributes, existences=existences,
                      anomalies=anomalies, unreadable=unreadable, issues=issues)
