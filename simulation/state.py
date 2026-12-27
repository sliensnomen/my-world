"""窗口感知的证据折叠：存在声明、异常，以及三个属性。

规则见 simulation/README.md 的「折叠规则」。本模块只实现，不重新解释。

三条硬规矩（审计二次意见）：

* 存在窗口自相矛盾时，依赖它的属性事件**不作定论**（证据保留，结论挂起）。
* 结构残缺或身份冲突的事件**不参与折叠**：不作支持、不作否定、不覆盖更早的有效证据。
* 否定逐条判相容：同一份证据不得同时出现在同一候选的支持与否定里。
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


def _identity(evidence: Evidence) -> tuple:
    """一份证据的身份：用来保证它不会同时落在支持与否定里。"""
    return (evidence.kind.value, evidence.card_id, evidence.rel,
            evidence.source_field, evidence.when_sort)


def _collect_endpoints(timeline: tuple[TimelineEntry, ...]):
    """返回 (start, end, unordered, blocked)：客体 id → 证据列表。

    `blocked` 是结构残缺或身份冲突的端点事件：它们不产生边界，只留证据。
    """
    start: dict[str, list[Evidence]] = {}
    end: dict[str, list[Evidence]] = {}
    unordered: dict[str, list[Evidence]] = {}
    blocked: dict[str, list[Evidence]] = {}
    for entry in timeline:
        kind = entry.event_kind
        if kind in START_KINDS:
            roles = (("start", entry.raw_leg("object"), f"{kind}.object"),)
        elif kind in END_KINDS:
            roles = (("end", entry.raw_leg("object"), f"{kind}.object"),)
        elif kind == "transform":
            roles = (("end", entry.raw_leg("object"), "transform.object"),
                     ("start", entry.raw_leg("result"), "transform.result"))
        else:
            continue
        for role, ids, source_field in roles:
            for obj in dict.fromkeys(ids):
                evidence = _event_evidence(entry, source_field)
                if not entry.usable:
                    blocked.setdefault(obj, []).append(evidence)
                    continue
                if not entry.orderable:
                    unordered.setdefault(obj, []).append(evidence)
                    continue
                target = start if role == "start" else end
                target.setdefault(obj, []).append(evidence)
    return start, end, unordered, blocked


def _fold_existence(subject: str, start, end, unordered, blocked):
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
        blocked=tuple(blocked.get(subject, [])),
        created=Claim("created", tuple(starts), created_negation),
        ended=Claim("ended", tuple(ends), ended_negation),
    )
    return existence, anomalies


def _window_text(start, end) -> str:
    left = "未开窗" if start is None else f"{start:g}"
    right = "未关窗" if end is None else f"{end:g}"
    return f"[{left}, {right}]"


def _axis_acts(axis: str, timeline: tuple[TimelineEntry, ...], windows, anomalies):
    """该轴上每个客体的动作。

    返回四个表：可定序动作、未定序证据、结构残缺证据、身份冲突证据。
    落在存在窗口外的动作进 anomalies，既不作支持也不作否定。
    """
    kinds = AXES[axis]
    ordered: dict[str, list] = {}
    unordered: dict[str, list] = {}
    incomplete: dict[str, list] = {}
    identity: dict[str, list] = {}
    for entry in timeline:
        if entry.event_kind not in kinds:
            continue
        # 客体与受方都取**原始字段**里认得出的 id：形状坏掉的腿在 legs 里是空的，
        # 残缺事件若按 legs 归类就会整笔蒸发（P1-1）。
        objects = tuple(dict.fromkeys(entry.raw_leg("object")))
        to_ids = tuple(dict.fromkeys(entry.raw_leg("to")))
        source_field = f"{entry.event_kind}.to"
        if not entry.usable:
            # 结构残缺或身份冲突：证据留下，不参与折叠，也不覆盖更早的有效证据
            if objects:
                target = identity if entry.identity_conflict else incomplete
                for obj in objects:
                    target.setdefault(obj, []).append(
                        (_event_evidence(entry, source_field), to_ids))
            continue
        if not objects or not to_ids:
            continue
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
    return ordered, unordered, incomplete, identity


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


def _fold_attribute(axis: str, subject: str, acts, unordered_items, incomplete_items,
                    identity_items, assertion_items,
                    existence_conflict: bool, existence_incomplete: bool,
                    existence_unordered: bool):
    buckets: dict[str, dict[str, list[Evidence]]] = {}

    def bucket(value: str) -> dict[str, list[Evidence]]:
        return buckets.setdefault(value, {"support": [], "negation": [],
                                          "superseded": [], "unorderable": [],
                                          "incomplete": [], "identity_conflict": []})

    current: list = []
    earlier: list = []
    if acts:
        last = acts[-1][0]
        current = [a for a in acts if a[0] == last]
        earlier = [a for a in acts if a[0] < last]

    # 不可用证据：只留痕，不作支持也不作否定
    for items, key in ((unordered_items, "unorderable"),
                       (incomplete_items, "incomplete"),
                       (identity_items, "identity_conflict")):
        for ev, to_ids in items:
            for value in to_ids:
                bucket(value)[key].append(ev)

    for _when, entry, to_ids in current:
        ev = _event_evidence(entry, f"{entry.event_kind}.to")
        for value in to_ids:
            bucket(value)["support"].append(ev)

    for _when, entry, to_ids in earlier:
        ev = _event_evidence(entry, f"{entry.event_kind}.to")
        for value in to_ids:
            bucket(value)["superseded"].append(ev)

    assertion_values: dict[str, list[Evidence]] = {}
    for value, ev in assertion_items:
        bucket(value)["support"].append(ev)
        assertion_values.setdefault(value, []).append(ev)

    # 否定逐条判相容，且必须排在**全部支持证据落位之后**（否则只由断言支撑的候选
    # 拿不到来自流水的否定）：
    #   * 当前组里受方不含该值的事件否定该值（同一事件内多值不互为否定）；
    #   * 断言值 ≠ 该值的断言否定该值（断言互搏、断言与流水打架都从这里来）。
    for value in sorted(buckets):
        b = buckets[value]
        if not b["support"] and not b["superseded"]:
            # 只出现在不可用桶里的候选：保留候选位，但不注入否定——一笔可能更晚的
            # 未定序／残缺事件不该被更早的有效流水「否定」（P2-3）。
            continue
        support_ids = {_identity(x) for x in b["support"]}
        for _when, entry, to_ids in current:
            if value in to_ids:
                continue
            ev = _event_evidence(entry, f"{entry.event_kind}.to")
            if _identity(ev) in support_ids:
                continue
            b["negation"].append(ev)
        for other, evs in sorted(assertion_values.items()):
            if other == value:
                continue
            for ev in evs:
                if _identity(ev) in support_ids:
                    continue
                b["negation"].append(ev)

    candidates = tuple(
        Candidate(value=value,
                  support=tuple(buckets[value]["support"]),
                  negation=tuple(x for x in buckets[value]["negation"]
                                 if _identity(x) not in {_identity(y)
                                                         for y in buckets[value]["support"]}),
                  superseded=tuple(buckets[value]["superseded"]),
                  unorderable=tuple(buckets[value]["unorderable"]),
                  incomplete=tuple(buckets[value]["incomplete"]),
                  identity_conflict=tuple(buckets[value]["identity_conflict"]))
        for value in sorted(buckets))
    return Attribute(
        axis, subject, candidates,
        tuple(ev for ev, _to in unordered_items),
        tuple(ev for ev, _to in incomplete_items),
        tuple(ev for ev, _to in identity_items),
        existence_conflict, existence_incomplete, existence_unordered)


def fold(index, cards: dict[str, CardRef], timeline: tuple[TimelineEntry, ...]):
    """返回 (属性表, 存在表, 异常)。属性表键是 (轴, 客体 id)。"""
    start, end, unordered, blocked = _collect_endpoints(timeline)
    subjects = sorted(set(start) | set(end) | set(unordered) | set(blocked))
    existences: dict[str, Existence] = {}
    anomalies: list[Anomaly] = []
    windows: dict[str, tuple[float | None, float | None]] = {}
    existence_conflict: dict[str, bool] = {}
    existence_incomplete: dict[str, bool] = {}
    existence_unordered: dict[str, bool] = {}
    for subject in subjects:
        existence, found = _fold_existence(subject, start, end, unordered, blocked)
        existences[subject] = existence
        anomalies.extend(found)
        windows[subject] = existence.interval
        existence_conflict[subject] = existence.interval_conflict
        existence_incomplete[subject] = bool(existence.blocked)
        # 未定序端点可能改变事件合法性（它也许发生在事件之前，也许之后）：
        # V1 保守阻塞，不做完整历史分支搜索。
        existence_unordered[subject] = bool(existence.unordered)
    for entry in timeline:
        if entry.identity_conflict:
            anomalies.append(Anomaly(
                "duplicate-identity", entry.card_id or entry.rel,
                _event_evidence(entry, "id"),
                f"事件 id `{entry.card_id}` 出现多次，身份冲突；该事件不参与状态计算"))
        if (not entry.usable and not entry.raw_leg("object")
                and not entry.raw_leg("result")):
            anomalies.append(Anomaly(
                "unattributable-event", entry.card_id or entry.rel,
                _event_evidence(entry, "object"),
                "残缺事件提不出任何客体 id，无法归到任何客体上；只记录，不参与状态计算"))
    attributes: dict[tuple[str, str], Attribute] = {}
    for axis in sorted(AXES):
        ordered_acts, unordered_acts, incomplete_acts, identity_acts = _axis_acts(
            axis, timeline, windows, anomalies)
        assertions = _assertions(axis, index, cards)
        for subject in sorted(set(ordered_acts) | set(unordered_acts)
                              | set(incomplete_acts) | set(identity_acts)
                              | set(assertions)):
            attributes[(axis, subject)] = _fold_attribute(
                axis, subject,
                ordered_acts.get(subject, []),
                unordered_acts.get(subject, []),
                incomplete_acts.get(subject, []),
                identity_acts.get(subject, []),
                assertions.get(subject, []),
                existence_conflict.get(subject, False),
                existence_incomplete.get(subject, False),
                existence_unordered.get(subject, False))
    anomalies.sort(key=lambda a: (a.kind, a.subject, a.evidence.rel,
                                  a.evidence.card_id or ""))
    return attributes, existences, tuple(anomalies)
