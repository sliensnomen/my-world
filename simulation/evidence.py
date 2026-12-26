"""证据与四值：一条证据长什么样，一个断言的证据状态怎么算。

本模块是 simulation/ 的最底层，只认证据（Evidence）、候选（Candidate）、
属性（Attribute）、存在声明（Existence）与异常（Anomaly）。它不读文件、
不认识卡片格式——那些在 store/ 与 timeline.py。

四值口径见 simulation/README.md：「没提到」不是否定，否定只来自协议可表达的来源。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

RESOLUTION_CONFLICT = "conflict"
RESOLUTION_UNORDERED = "unordered"
RESOLUTION_MULTI = "multi-candidate"
RESOLUTION_DETERMINED = "determined"
RESOLUTION_ASSERTION = "assertion-only"
RESOLUTION_NONE = "no-evidence"


def _plain(value):
    """把 YAML 可能解出的非 JSON 值压成可序列化的原样文本。

    `when` / `event_kind` 的原值要保留，但契约外的形状（YAML 日期对象、NaN、
    Infinity）不能直接进 json.dumps——原始值以可读文本留下，不丢不抛。
    """
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        return value
    return str(value)


class Status(str, Enum):
    """四值证据状态。"""

    TRUE = "True"
    FALSE = "False"
    UNKNOWN = "Unknown"
    BOTH = "Both"

    @classmethod
    def from_evidence(cls, support, negation) -> "Status":
        has_support = bool(support)
        has_negation = bool(negation)
        if has_support and has_negation:
            return cls.BOTH
        if has_support:
            return cls.TRUE
        if has_negation:
            return cls.FALSE
        return cls.UNKNOWN


class EvidenceKind(str, Enum):
    EVENT = "event"          # 事件流水
    ASSERTION = "assertion"  # 作者断言（owns / custody_of）


class Ordering(str, Enum):
    WHEN_SORT = "when_sort"      # 有排序键，参与折叠
    UNORDERABLE = "unorderable"  # 缺排序键或写坏，不参与折叠
    NONE = "none"                # 断言没有时间


@dataclass(frozen=True)
class Evidence:
    """一条证据：来源卡片、版本口径、原始时间与排序依据。"""

    kind: EvidenceKind
    card_id: str | None
    rel: str
    digest: str
    card_status: str | None
    source_field: str
    event_kind: object = None
    when: object = None
    when_sort: float | None = None
    ordering: Ordering = Ordering.NONE
    superseded_by: str | None = None

    def to_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "card_id": self.card_id,
            "rel": self.rel,
            "digest": self.digest,
            "card_status": self.card_status,
            "source_field": self.source_field,
            "event_kind": _plain(self.event_kind),
            "when": _plain(self.when),
            "when_sort": self.when_sort,
            "ordering": self.ordering.value,
            "superseded_by": self.superseded_by,
        }


@dataclass(frozen=True)
class Candidate:
    """一个候选值及其证据。

    `support` 只算「仍然成立」的支持；被更晚流水覆盖的更早证据留在 `superseded`，
    无法定序的证据留在 `unorderable`——两者都不计入四值。
    """

    value: str
    support: tuple[Evidence, ...] = ()
    negation: tuple[Evidence, ...] = ()
    superseded: tuple[Evidence, ...] = ()
    unorderable: tuple[Evidence, ...] = ()

    @property
    def status(self) -> Status:
        return Status.from_evidence(self.support, self.negation)

    def to_dict(self) -> dict:
        return {
            "value": self.value,
            "status": self.status.value,
            "support": [e.to_dict() for e in self.support],
            "negation": [e.to_dict() for e in self.negation],
            "superseded": [e.to_dict() for e in self.superseded],
            "unorderable": [e.to_dict() for e in self.unorderable],
        }


@dataclass(frozen=True)
class Attribute:
    """一个属性（holder / custodian / location）的全部候选与证据。"""

    name: str
    subject: str
    candidates: tuple[Candidate, ...] = ()
    unordered: tuple[Evidence, ...] = ()

    @property
    def supported(self) -> tuple[Candidate, ...]:
        return tuple(c for c in self.candidates if c.support)

    @property
    def resolution(self) -> str:
        if any(c.support and c.negation for c in self.candidates):
            return RESOLUTION_CONFLICT
        if self.unordered:
            return RESOLUTION_UNORDERED
        supported = self.supported
        if len(supported) > 1:
            return RESOLUTION_MULTI
        if len(supported) == 1:
            has_event = any(e.kind is EvidenceKind.EVENT for e in supported[0].support)
            return RESOLUTION_DETERMINED if has_event else RESOLUTION_ASSERTION
        return RESOLUTION_NONE

    @property
    def status(self) -> Status:
        if any(c.support and c.negation for c in self.candidates):
            return Status.BOTH
        supported = self.supported
        if len(supported) == 1 and not supported[0].negation and not self.unordered:
            return Status.TRUE
        if not supported and any(c.negation for c in self.candidates):
            return Status.FALSE
        return Status.UNKNOWN

    @property
    def value(self) -> str | None:
        if self.resolution in (RESOLUTION_DETERMINED, RESOLUTION_ASSERTION):
            return self.supported[0].value
        return None

    @property
    def gaps(self) -> tuple[str, ...]:
        gaps: list[str] = []
        if self.unordered:
            gaps.append(f"{len(self.unordered)} 笔事件缺 when_sort，无法定序")
        resolution = self.resolution
        if resolution == RESOLUTION_MULTI:
            gaps.append("同一时刻有多个候选受方，未定序")
        elif resolution == RESOLUTION_CONFLICT:
            gaps.append("存在互相矛盾的证据")
        elif resolution == RESOLUTION_ASSERTION:
            gaps.append("只有作者断言，没有事件流水")
        elif resolution == RESOLUTION_NONE:
            gaps.append("没有任何支持证据")
        return tuple(gaps)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "subject": self.subject,
            "status": self.status.value,
            "resolution": self.resolution,
            "value": self.value,
            "candidates": [c.to_dict() for c in self.candidates],
            "unordered": [e.to_dict() for e in self.unordered],
            "gaps": list(self.gaps),
        }


@dataclass(frozen=True)
class Claim:
    """一个存在声明（created / ended）及其证据。"""

    name: str
    support: tuple[Evidence, ...] = ()
    negation: tuple[Evidence, ...] = ()

    @property
    def status(self) -> Status:
        return Status.from_evidence(self.support, self.negation)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "status": self.status.value,
            "support": [e.to_dict() for e in self.support],
            "negation": [e.to_dict() for e in self.negation],
        }


@dataclass(frozen=True)
class Existence:
    """存在状态：开窗与关窗证据、存在区间、两个声明。"""

    subject: str
    start: tuple[Evidence, ...] = ()
    end: tuple[Evidence, ...] = ()
    unordered: tuple[Evidence, ...] = ()
    created: Claim = Claim("created")
    ended: Claim = Claim("ended")

    @property
    def _bounds(self) -> tuple[float | None, float | None]:
        starts = [e.when_sort for e in self.start if e.when_sort is not None]
        ends = [e.when_sort for e in self.end if e.when_sort is not None]
        return (min(starts) if starts else None, min(ends) if ends else None)

    @property
    def interval_conflict(self) -> bool:
        """开窗与关窗矛盾：关窗更早（先死后生），或同刻既开窗又关窗。

        同刻没有先后，矛盾时不给区间——下游不许拿到 `start > end` 的反向区间。
        """
        start, end = self._bounds
        return start is not None and end is not None and end <= start

    @property
    def interval(self) -> tuple[float | None, float | None]:
        if self.interval_conflict:
            return (None, None)
        return self._bounds

    def to_dict(self) -> dict:
        start, end = self.interval
        return {
            "subject": self.subject,
            "interval": [start, end],
            "interval_conflict": self.interval_conflict,
            "start": [e.to_dict() for e in self.start],
            "end": [e.to_dict() for e in self.end],
            "unordered": [e.to_dict() for e in self.unordered],
            "created": self.created.to_dict(),
            "ended": self.ended.to_dict(),
        }


@dataclass(frozen=True)
class Anomaly:
    """异常证据：保留来源，但不进状态。"""

    kind: str
    subject: str
    evidence: Evidence
    detail: str

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "subject": self.subject,
            "evidence": self.evidence.to_dict(),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Entity:
    """实体身份：稳定 id、类型、来源。"""

    id: str
    type: str | None
    title: str | None
    source: str  # "card" | "reference"
    rel: str | None = None
    digest: str | None = None
    card_status: str | None = None
    superseded_by: str | None = None
    is_event_card: bool = False
    referenced_by: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "title": self.title,
            "source": self.source,
            "rel": self.rel,
            "digest": self.digest,
            "card_status": self.card_status,
            "superseded_by": self.superseded_by,
            "is_event_card": self.is_event_card,
            "referenced_by": list(self.referenced_by),
        }


@dataclass(frozen=True)
class Unreadable:
    """读不出来的卡片：只记录，不参与状态。"""

    rel: str
    error: str

    def to_dict(self) -> dict:
        return {"rel": self.rel, "error": self.error}
