"""事件卡 → 时间线：原始时间、排序依据、同刻分组、未定序。

只读。同刻没有先后（协议 1.8）：本模块只按 when_sort 分组，id 只用来让输出稳定，
不当成时序。缺排序键、event_kind 不在词表内的事件不参与折叠，但必须留在时间线里。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import ledger as event_ledger

from .evidence import Ordering, _plain


@dataclass(frozen=True)
class CardRef:
    """一张卡的身份与版本口径：id、相对路径、内容指纹、治理状态、承接者。"""

    card_id: str | None
    rel: str
    digest: str
    card_status: str | None
    superseded_by: str | None


@dataclass(frozen=True)
class TimelineEntry:
    """一笔事件在时间线上的样子。"""

    card_id: str | None
    rel: str
    digest: str
    card_status: str | None
    superseded_by: str | None
    event_kind: object
    when: object
    when_sort: float | None
    ordering: Ordering
    unorderable_reason: str | None
    legs: tuple[tuple[str, tuple[str, ...]], ...]
    declared: tuple[str, ...]
    bad_legs: tuple[str, ...]
    shape_errors: tuple[str, ...]
    same_instant: tuple[str, ...] = ()

    @property
    def orderable(self) -> bool:
        return self.ordering is Ordering.WHEN_SORT

    def leg(self, name: str) -> tuple[str, ...]:
        for key, ids in self.legs:
            if key == name:
                return ids
        return ()

    def to_dict(self) -> dict:
        return {
            "card_id": self.card_id,
            "rel": self.rel,
            "digest": self.digest,
            "card_status": self.card_status,
            "superseded_by": self.superseded_by,
            "event_kind": _plain(self.event_kind),
            "when": _plain(self.when),
            "when_sort": self.when_sort,
            "ordering": self.ordering.value,
            "unorderable_reason": self.unorderable_reason,
            "legs": {key: list(ids) for key, ids in self.legs},
            "declared": list(self.declared),
            "bad_legs": list(self.bad_legs),
            "shape_errors": list(self.shape_errors),
            "same_instant": list(self.same_instant),
        }


def file_digest(path: Path) -> str:
    """卡片文件内容的 sha256（版本指纹）。只读字节，不解析。"""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_cards(entries) -> dict[str, CardRef]:
    cards: dict[str, CardRef] = {}
    for entry in entries:
        if entry.parse_error:
            continue
        superseded = entry.meta.get("superseded_by")
        cards[entry.rel] = CardRef(
            card_id=entry.id,
            rel=entry.rel,
            digest=file_digest(entry.path),
            card_status=entry.status,
            superseded_by=superseded if isinstance(superseded, str) else None,
        )
    return cards


def read_timeline(entries, cards: dict[str, CardRef]) -> tuple[TimelineEntry, ...]:
    prelim: list[dict] = []
    for entry in entries:
        if entry.parse_error or not entry.id:
            continue
        if not event_ledger.is_event_card(entry):
            continue
        view = event_ledger.event_view(entry)
        card = cards[entry.rel]
        if event_ledger.is_complete_event(view) and view.when_sort is not None:
            ordering: Ordering = Ordering.WHEN_SORT
            reason: str | None = None
        elif not event_ledger.is_complete_event(view):
            ordering = Ordering.UNORDERABLE
            reason = "event_kind 不在词表内（含 x- 实验值），腿表未知"
        else:
            ordering = Ordering.UNORDERABLE
            reason = "缺 when_sort 或写坏，无法定序"
        prelim.append({
            "card_id": entry.id,
            "rel": entry.rel,
            "digest": card.digest,
            "card_status": card.card_status,
            "superseded_by": card.superseded_by,
            "event_kind": view.kind,
            "when": view.when,
            "when_sort": view.when_sort,
            "ordering": ordering,
            "unorderable_reason": reason,
            "legs": tuple((name, tuple(ids)) for name, ids in sorted(view.legs.items())),
            "declared": tuple(sorted(view.declared)),
            "bad_legs": tuple(sorted(view.bad_legs)),
            "shape_errors": tuple(view.shape_errors),
        })
    prelim.sort(key=lambda item: (
        0 if item["ordering"] is Ordering.WHEN_SORT else 1,
        item["when_sort"] if item["ordering"] is Ordering.WHEN_SORT else 0.0,
        item["card_id"] or item["rel"]))
    instants: dict[float, list[str]] = {}
    for item in prelim:
        if item["ordering"] is Ordering.WHEN_SORT:
            instants.setdefault(item["when_sort"], []).append(item["card_id"] or item["rel"])
    out: list[TimelineEntry] = []
    for item in prelim:
        peers: tuple[str, ...] = ()
        if item["ordering"] is Ordering.WHEN_SORT:
            group = instants[item["when_sort"]]
            if len(group) > 1:
                me = item["card_id"] or item["rel"]
                peers = tuple(sorted(x for x in group if x != me))
        out.append(TimelineEntry(same_instant=peers, **item))
    return tuple(out)
