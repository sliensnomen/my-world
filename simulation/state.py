"""窗口感知的证据折叠：存在声明、异常，以及三个属性。

规则见 simulation/README.md 的「折叠规则」。本模块只实现，不重新解释。
"""
from __future__ import annotations

import ledger as event_ledger

from .evidence import (Anomaly, Attribute, Candidate, Claim, Evidence, EvidenceKind,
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


def _window_text(start, end) -> str:
    left = "未开窗" if start is None else f"{start:g}"
    right = "未关窗" if end is None else f"{end:g}"
    return f"[{left}, {right}]"


def _axis_acts(axis: str, timeline: tuple[TimelineEntry, ...], windows, anomalies):
    """该轴上每个客体的动作：({客体: [(when_sort, 事件, 受方)]}, {客体: [(证据, 受方)]})。

    落在存在窗口外的动作进 anomalies，既不作支持也不作否定。
    """
    kinds = AXES[axis]
    ordered: dict[str, list] = {}
    unordered: dict[str, list] = {}
    for entry in timeline:
        if entry.event_kind not in kinds:
            continue
        objects = tuple(dict.fromkeys(entry.leg("object")))
        to_ids = tuple(dict.fromkeys(entry.leg("to")))
        if not objects or not to_ids:
            continue
        source_field = f"{entry.event_kind}.to"
        if not entry.orderable:
            for obj in objects:
                unordered.setdefault(obj, []).append(
                    (_event_evidence(entry, source_field), to_ids))
            continue
        for obj in objects:
            start, end = windows.get(obj, (None, None))
            if ((start is not None and entry.when_sort < start)
                    or (end is not None and entry.when_sort > end)):
                anomalies.append(Anomaly(
                    "outside-existence-window", obj,
                    _event_evidence(entry, source_field),
                    f"事件 when_sort={entry.when_sort:g} 落在存在窗口 "
                    f"{_window_text(start, end)} 之外，不作有效状态"))
                continue
            ordered.setdefault(obj, []).append((entry.when_sort, entry, to_ids))
    for obj in ordered:
        ordered[obj].sort(key=lambda act: (act[0], act[1].card_id or act[1].rel))
    return ordered, unordered


def _assertions(axis: str, index, cards: dict[str, CardRef]):
    """该轴上每个客体的作者断言：{客体: [(断言值, 证据)]}。"""
    out: dict[str, list] = {}
    for card_id in sorted(index):
        entry = index[card_id]
        if entry.parse_error or not entry.id:
            continue
        if axis == "holder":
            targets = [r.target for r in entry.edges_of("owns")]
            source_field = "owns"
        elif axis == "custodian":
            targets = event_ledger.custody_assertions(entry)
            source_field = "custody_of"
        else:
            continue
        card = cards[entry.rel]
        for target in dict.fromkeys(targets):
            out.setdefault(target, []).append(
                (entry.id, _assertion_evidence(card, source_field)))
    return out


def _fold_attribute(axis: str, subject: str, acts, unordered_items, assertion_items):
    buckets: dict[str, dict[str, list[Evidence]]] = {}

    def bucket(value: str) -> dict[str, list[Evidence]]:
        return buckets.setdefault(value, {"support": [], "negation": [],
                                          "superseded": [], "unorderable": []})

    current: list = []
    earlier: list = []
    if acts:
        last = acts[-1][0]
        current = [a for a in acts if a[0] == last]
        earlier = [a for a in acts if a[0] < last]

    current_values: set[str] = set()
    for _when, entry, to_ids in current:
        ev = _event_evidence(entry, f"{entry.event_kind}.to")
        for value in to_ids:
            bucket(value)["support"].append(ev)
            current_values.add(value)

    for _when, entry, to_ids in earlier:
        ev = _event_evidence(entry, f"{entry.event_kind}.to")
        for value in to_ids:
            b = bucket(value)
            b["superseded"].append(ev)
            if value not in current_values:
                for _w, c_entry, _to in current:
                    b["negation"].append(
                        _event_evidence(c_entry, f"{c_entry.event_kind}.to"))

    # 同刻组内：受方不含该值的**其它事件**否定该值（同一事件内多值不互为否定）
    for value in sorted(current_values):
        for _when, entry, to_ids in current:
            if value not in to_ids:
                bucket(value)["negation"].append(
                    _event_evidence(entry, f"{entry.event_kind}.to"))

    for ev, to_ids in unordered_items:
        for value in to_ids:
            bucket(value)["unorderable"].append(ev)

    assertion_values: dict[str, list[Evidence]] = {}
    for value, ev in assertion_items:
        bucket(value)["support"].append(ev)
        assertion_values.setdefault(value, []).append(ev)

    if current:
        allowed = set(current[0][2])
        for _w, _e, to_ids in current[1:]:
            allowed &= set(to_ids)
        for value, evs in sorted(assertion_values.items()):
            if value in allowed:
                continue
            for ev in evs:
                for _w, c_entry, _to in current:
                    bucket(value)["negation"].append(
                        _event_evidence(c_entry, f"{c_entry.event_kind}.to"))
                for v in sorted(current_values):
                    bucket(v)["negation"].append(ev)

    for value, evs in sorted(assertion_values.items()):
        for other, other_evs in sorted(assertion_values.items()):
            if other == value:
                continue
            for ev in other_evs:
                bucket(value)["negation"].append(ev)

    candidates = tuple(
        Candidate(value=value,
                  support=tuple(buckets[value]["support"]),
                  negation=tuple(buckets[value]["negation"]),
                  superseded=tuple(buckets[value]["superseded"]),
                  unorderable=tuple(buckets[value]["unorderable"]))
        for value in sorted(buckets))
    return Attribute(axis, subject, candidates,
                     tuple(ev for ev, _to in unordered_items))


def fold(index, cards: dict[str, CardRef], timeline: tuple[TimelineEntry, ...]):
    """返回 (属性表, 存在表, 异常)。属性表键是 (轴, 客体 id)。"""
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
    for axis in sorted(AXES):
        ordered_acts, unordered_acts = _axis_acts(axis, timeline, windows, anomalies)
        assertions = _assertions(axis, index, cards)
        for subject in sorted(set(ordered_acts) | set(unordered_acts) | set(assertions)):
            attributes[(axis, subject)] = _fold_attribute(
                axis, subject,
                ordered_acts.get(subject, []),
                unordered_acts.get(subject, []),
                assertions.get(subject, []))
    anomalies.sort(key=lambda a: (a.kind, a.subject, a.evidence.rel,
                                  a.evidence.card_id or ""))
    return attributes, existences, tuple(anomalies)
