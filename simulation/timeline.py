"""事件卡 → 时间线：原始时间、排序依据、同刻分组、未定序与结构残缺。

只读。同刻没有先后（协议 1.8）：本模块只按 when_sort 分组，id 只用来让输出稳定，
不当成时序。缺排序键、event_kind 不在词表内的事件不参与折叠，但必须留在时间线里。

同刻关系用**共享时间组**表示：每个事件只存 `instant_size`（同刻可定序事件数，含自己），
同刻成员按需用 `same_instant_peers()` 查——事件上不存同伴清单，存储不随同刻事件数平方增长。

结构残缺（缺必填腿、必填腿为空、腿写坏、`when` / `when_sort` 形状错）用
`ledger.REQUIRED_LEGS` 与 `event_view` 的 `shape_errors` 判定，原始事件与错误原因都保留。
事件 id 重复（身份冲突）逐条标出，两条都留、都不参与状态计算。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import ledger as event_ledger
from store import ID_RE

from .evidence import Ordering, _plain

#: 折叠真正会读的腿：它们的形状错会阻断状态计算（`object` / `to` / `result`）。
FOLDING_LEGS = ("object", "to", "result")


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
    structural_errors: tuple[str, ...] = ()
    identity_conflict: bool = False
    instant_size: int = 0
    raw_legs: tuple[tuple[str, tuple[str, ...]], ...] = ()

    @property
    def orderable(self) -> bool:
        return self.ordering is Ordering.WHEN_SORT

    @property
    def usable(self) -> bool:
        """结构完整且身份唯一——只有这样的事件才参与状态计算。"""
        return not self.structural_errors and not self.identity_conflict

    def leg(self, name: str) -> tuple[str, ...]:
        for key, ids in self.legs:
            if key == name:
                return ids
        return ()

    def raw_leg(self, name: str) -> tuple[str, ...]:
        """原始字段里**认得出**的 id：标量取它本身，列表取其中的字符串元素。

        形状坏掉的腿（`object: lamp` 漏了方括号）在 `legs` 里是空的，残缺事件若按 `legs`
        归类就会整笔蒸发；路由不可用事件时必须用这份原始 id。
        """
        for key, ids in self.raw_legs:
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
            "structural_errors": list(self.structural_errors),
            "identity_conflict": self.identity_conflict,
            "instant_size": self.instant_size,
            "raw_legs": {key: list(ids) for key, ids in self.raw_legs},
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


def _raw_leg_ids(meta, name: str) -> tuple[str, ...]:
    raw = meta.get(name)
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, list):
        return tuple(x for x in raw if isinstance(x, str))
    return ()


def structural_errors(view) -> tuple[str, ...]:
    """结构残缺的原因——只有它们阻断状态计算。

    收三类：必填腿（`ledger.REQUIRED_LEGS`）缺 / 空 / 写坏；折叠腿
    （`object` / `to` / `result`）写坏；必填腿与折叠腿里的 id 不符合协议格式。

    **不收**：`when` 与 `when_sort` 的形状错（`when` 只是展示刻度，`when_sort` 写坏由
    `Ordering.UNORDERABLE` 表达），以及非必填腿（如 `transfer` 的 `from`）的形状错——它们
    留在 `shape_errors` 里供追踪，不阻断 `when_sort` 有效的折叠。
    """
    errors: list[str] = []
    required = event_ledger.REQUIRED_LEGS.get(view.kind) if isinstance(view.kind, str) else None
    required = required or ()
    for leg in required:
        if leg not in view.declared:
            errors.append(f"缺必填腿 `{leg}`（{view.kind} 必填）")
        elif leg in view.bad_legs:
            errors.append(f"必填腿 `{leg}` 写坏")
        elif not view.legs.get(leg):
            errors.append(f"必填腿 `{leg}` 为空")
    for leg in FOLDING_LEGS:
        if leg in view.bad_legs and leg not in required:
            errors.append(f"折叠腿 `{leg}` 写坏")
    checked = set(required) | set(FOLDING_LEGS)
    for leg, ids in sorted(view.legs.items()):
        if leg not in checked:
            continue
        for i, value in enumerate(ids):
            if not ID_RE.match(value):
                errors.append(f"腿 `{leg}[{i}]` 的 id `{value}` 不符合 id 格式")
    return tuple(errors)


def same_instant_peers(timeline, card_id: str) -> tuple[str, ...]:
    """与该事件同刻（when_sort 相同）的其它可定序事件 id，按 id 稳定序。

    需要时再算：事件上只存同刻事件数，不存同伴清单。
    """
    target = None
    for entry in timeline:
        if (entry.card_id or entry.rel) == card_id:
            target = entry
            break
    if target is None or not target.orderable:
        return ()
    instant = target.when_sort
    return tuple(sorted((e.card_id or e.rel) for e in timeline
                        if e.orderable and e.when_sort == instant
                        and (e.card_id or e.rel) != card_id))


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
            "structural_errors": structural_errors(view),
            "raw_legs": tuple((name, _raw_leg_ids(entry.meta, name)) for name in FOLDING_LEGS),
        })
    prelim.sort(key=lambda item: (
        0 if item["ordering"] is Ordering.WHEN_SORT else 1,
        item["when_sort"] if item["ordering"] is Ordering.WHEN_SORT else 0.0,
        item["card_id"] or item["rel"]))
    # 身份冲突按**全库**的 id 统计：实体卡与事件卡撞同一个 id 也算（store.collect 会报 CA114）
    identity_counts: dict[str, int] = {}
    for entry in entries:
        if entry.parse_error or not entry.id:
            continue
        identity_counts[entry.id] = identity_counts.get(entry.id, 0) + 1
    instants: dict[float, int] = {}
    for item in prelim:
        if item["ordering"] is Ordering.WHEN_SORT:
            instants[item["when_sort"]] = instants.get(item["when_sort"], 0) + 1
    out: list[TimelineEntry] = []
    for item in prelim:
        key = item["card_id"] or item["rel"]
        out.append(TimelineEntry(
            identity_conflict=identity_counts[key] > 1,
            instant_size=instants.get(item["when_sort"], 0)
            if item["ordering"] is Ordering.WHEN_SORT else 0,
            **item))
    return tuple(out)
