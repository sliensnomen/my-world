"""判定跳过的可见性报告：只读视图，不执行任何 Finding 规则。"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass

import ledger

REASONS = frozenset({
    "missing_when_sort",
    "assertion_exemption",
    "same_moment_unordered",
})

MISSING_WHEN_SORT_RULES = ("CA701", "CA703", "CA705", "CA708", "CA711",
                           "CA712", "CA713")


@dataclass(frozen=True)
class Skip:
    rule: str
    entry: str
    reason: str
    detail: str


def _entries(views):
    return getattr(views, "class_entries", views)


def _is_finite_number(value) -> bool:
    return (isinstance(value, int | float) and not isinstance(value, bool)
            and value == value and value not in (float("inf"), float("-inf")))


def _complete_event(entry) -> bool:
    meta = entry.meta
    if meta.get("type") != "event":
        return False
    required = ledger.REQUIRED_LEGS.get(meta.get("event_kind"))
    if not required:
        return False
    return all(isinstance(meta.get(leg), list) and meta.get(leg) for leg in required)


def _owns(entry) -> list[str]:
    if hasattr(entry, "edges_of"):
        return [edge.target for edge in entry.edges_of("owns")]
    raw = entry.meta.get("owns")
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []


def _canon_owned(entries) -> dict[str, set[str]]:
    owned: dict[str, set[str]] = {}
    for entry in entries:
        if entry.parse_error or entry.id is None:
            continue
        if entry.meta.get("status") != "canon":
            continue
        for target in _owns(entry):
            owned.setdefault(target, set()).add(entry.id)
    return owned


def _add(skips: list[Skip], rule: str, entry: str, reason: str, detail: str) -> None:
    skips.append(Skip(rule=rule, entry=entry, reason=reason, detail=detail))


def analyze_coverage(views, packs, disabled) -> dict:
    """统计三类「规则没机会执行」的跳过；不调用任何 Finding emit。"""
    entries = [entry for entry in _entries(views) if not entry.parse_error]
    events = [entry for entry in entries if _complete_event(entry)]
    skips: list[Skip] = []

    for entry in events:
        if entry.meta.get("when") is None or "when_sort" in entry.meta:
            continue
        for rule in MISSING_WHEN_SORT_RULES:
            _add(skips, rule, entry.rel, "missing_when_sort",
                 "完整事件缺 when_sort；时序/账平规则 fail-open")

    owned = _canon_owned(entries)
    for entry in events:
        kind = entry.meta.get("event_kind")
        if kind not in ("transfer", "grant"):
            continue
        froms = entry.meta.get("from")
        if not isinstance(froms, list):
            continue
        objects = entry.meta.get("object")
        objects = objects if isinstance(objects, list) else []
        if any(source in owned.get(obj, set())
               for source in froms for obj in objects):
            _add(skips, "CA703", entry.rel, "assertion_exemption",
                 "canon owns 断言已给出来源；无源之财分支未执行")

    groups: dict[tuple, list] = {}
    for entry in events:
        sort = entry.meta.get("when_sort")
        if not _is_finite_number(sort):
            continue
        kind = entry.meta.get("event_kind")
        objects = entry.meta.get("object")
        key_objects = (tuple(sorted(item for item in objects
                                    if isinstance(item, str)))
                       if isinstance(objects, list) else ())
        groups.setdefault((sort, kind, key_objects), []).append(entry)
    for (sort, kind, _objects), group in groups.items():
        if len(group) < 2:
            continue
        if kind in ("transfer", "grant"):
            results = {
                tuple(sorted(item for item in (entry.meta.get("to") or [])
                             if isinstance(item, str)))
                for entry in group
            }
            if len(results) > 1:
                ids = "、".join(sorted(entry.id for entry in group if entry.id))
                _add(skips, "CA703", min(group, key=lambda e: e.rel).rel,
                     "same_moment_unordered",
                     f"when_sort={sort} 的同刻 {kind} 结果不一致（{ids}）")
        elif kind in ("join", "leave"):
            ids = "、".join(sorted(entry.id for entry in group if entry.id))
            _add(skips, "CA701", min(group, key=lambda e: e.rel).rel,
                 "same_moment_unordered",
                 f"when_sort={sort} 的同刻 {kind} 未定序（{ids}）")

    rules = sorted({rule.id for pack in packs for rule in pack.rules})
    counts = Counter(skip.reason for skip in skips)
    return {
        "entries_read": len(entries),
        "rules_selected": rules,
        "skips": [asdict(skip) for skip in skips],
        "skip_counts": {reason: counts.get(reason, 0) for reason in sorted(REASONS)},
        "not_enabled": sorted(disabled),
    }


def render_coverage(report: dict) -> str:
    counts = report["skip_counts"]
    lines = [
        f"覆盖报告：读入 {report['entries_read']} 条 | "
        f"选定规则 {len(report['rules_selected'])} 条 | "
        f"跳过 {sum(counts.values())} 次",
    ]
    if not report["skips"]:
        lines.append("没有记录到判定跳过。")
        return "\n".join(lines)
    for reason in sorted(REASONS):
        if counts.get(reason):
            lines.append(f"  {reason}: {counts[reason]}")
    by_reason = {}
    for skip in report["skips"]:
        by_reason.setdefault(skip["reason"], []).append(skip)
    for reason in sorted(by_reason):
        for skip in by_reason[reason]:
            lines.append(f"  [{skip['rule']}] {skip['entry']}: {skip['detail']}")
    return "\n".join(lines)
