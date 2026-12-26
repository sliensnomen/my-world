"""窗口感知的证据折叠：存在声明、异常，以及三个属性。

规则见 simulation/README.md 的「折叠规则」。本模块只实现，不重新解释。
"""
from __future__ import annotations

import ledger as event_ledger

from .evidence import (Anomaly, Attribute, Claim, Evidence, EvidenceKind,
                       Existence, Ordering)
from .timeline import CardRef, TimelineEntry

AXES: dict[str, tuple[str, ...]] = {
    "holder": ("transfer", "grant"),
    "custodian": ("custody",),
    "location": ("move",),
}
START_KINDS = ("birth", "create")
END_KINDS = ("death", "destroy")


def _event_evidence(entry: TimelineEntry, source_field: str) -> Evidence:
    return Evidence(
        kind=EvidenceKind.EVENT,
        card_id=entry.card_id,
        rel=entry.rel,
        digest=entry.digest,
        card_status=entry.card_status,
        source_field=source_field,
        event_kind=entry.event_kind,
        when=entry.when,
        when_sort=entry.when_sort,
        ordering=entry.ordering,
        superseded_by=entry.superseded_by,
    )


def _assertion_evidence(card: CardRef, source_field: str) -> Evidence:
    return Evidence(
        kind=EvidenceKind.ASSERTION,
        card_id=card.card_id,
        rel=card.rel,
        digest=card.digest,
        card_status=card.card_status,
        source_field=source_field,
        ordering=Ordering.NONE,
        superseded_by=card.superseded_by,
    )


def _collect_endpoints(timeline: tuple[TimelineEntry, ...]):
    """返回 (start, end, unordered)：客体 id → 证据列表。"""
    start: dict[str, list[Evidence]] = {}
    end: dict[str, list[Evidence]] = {}
    unordered: dict[str, list[Evidence]] = {}
    for entry in timeline:
        kind = entry.event_kind
        if kind in START_KINDS:
            roles = (("start", entry.leg("object"), f"{kind}.object"),)
        elif kind in END_KINDS:
            roles = (("end", entry.leg("object"), f"{kind}.object"),)
        elif kind == "transform":
            roles = (("end", entry.leg("object"), "transform.object"),
                     ("start", entry.leg("result"), "transform.result"))
        else:
            continue
        for role, ids, source_field in roles:
            for obj in dict.fromkeys(ids):
                evidence = _event_evidence(entry, source_field)
                if not entry.orderable:
                    unordered.setdefault(obj, []).append(evidence)
                    continue
                target = start if role == "start" else end
                target.setdefault(obj, []).append(evidence)
    return start, end, unordered


def _fold_existence(subject: str, start, end, unordered):
    starts = list(start.get(subject, []))
    ends = list(end.get(subject, []))
    anomalies: list[Anomaly] = []
    start_times = [e.when_sort for e in starts if e.when_sort is not None]
    end_times = [e.when_sort for e in ends if e.when_sort is not None]
    earliest_start = min(start_times) if start_times else None
    earliest_end = min(end_times) if end_times else None
    for extra in starts[1:]:
        anomalies.append(Anomaly("endpoint-duplicate", subject, extra,
                                 "同一客体有多笔开窗事件（协议 CA714 口径）"))
    for extra in ends[1:]:
        anomalies.append(Anomaly("endpoint-duplicate", subject, extra,
                                 "同一客体有多笔关窗事件（协议 CA714 口径）"))
    created_negation = tuple(
        e for e in ends
        if earliest_start is not None and e.when_sort is not None
        and e.when_sort <= earliest_start)
    ended_negation = tuple(
        e for e in starts
        if earliest_end is not None and e.when_sort is not None
        and e.when_sort >= earliest_end)
    if earliest_start is not None and earliest_end is not None:
        if earliest_end < earliest_start:
            anomalies.append(Anomaly("endpoint-order", subject, ends[0],
                                     "先死后生：关窗早于开窗"))
        elif earliest_end == earliest_start:
            anomalies.append(Anomaly("endpoint-order", subject, ends[0],
                                     "同刻既开窗又关窗，未定序"))
    existence = Existence(
        subject=subject,
        start=tuple(starts),
        end=tuple(ends),
        unordered=tuple(unordered.get(subject, [])),
        created=Claim("created", tuple(starts), created_negation),
        ended=Claim("ended", tuple(ends), ended_negation),
    )
    return existence, anomalies


def fold(index, cards: dict[str, CardRef], timeline: tuple[TimelineEntry, ...]):
    """返回 (属性表, 存在表, 异常)。属性表在 Task 4 填充。"""
    start, end, unordered = _collect_endpoints(timeline)
    subjects = sorted(set(start) | set(end) | set(unordered))
    existences: dict[str, Existence] = {}
    anomalies: list[Anomaly] = []
    windows: dict[str, tuple[float | None, float | None]] = {}
    for subject in subjects:
        existence, found = _fold_existence(subject, start, end, unordered)
        existences[subject] = existence
        anomalies.extend(found)
        windows[subject] = existence.interval
    attributes: dict[tuple[str, str], Attribute] = {}
    return attributes, existences, tuple(anomalies)
