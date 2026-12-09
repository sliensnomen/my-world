"""判定跳过的可见性报告：只读视图，不执行任何 Finding 规则。"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

import ledger
from judges.ca.vocab import KIND_INITIAL_SET, LAYER_INDEX
from judges.cl.structure import flow_schema_errors
from store.layout import ENTRY_DIRS, SKIP_DIRS

REASONS = frozenset({
    "missing_when_sort",
    "missing_layer",
    "missing_quantitative",
    "assertion_exemption",
    "same_moment_unordered",
    "dangling_target",
    "out_of_scan_scope",
    "pack_disabled",
})

REASON_LABELS = {
    "missing_when_sort": "缺 when_sort",
    "missing_layer": "layer 不可比较",
    "missing_quantitative": "定量字段缺失或形状坏",
    "assertion_exemption": "断言豁免",
    "same_moment_unordered": "同刻未定序",
    "dangling_target": "目标悬空",
    "out_of_scan_scope": "未读文件",
    "pack_disabled": "规则被关闭",
}

MISSING_WHEN_SORT_RULES = ("CA701", "CA703", "CA705", "CA708", "CA711",
                           "CA712", "CA713")
NON_CARD_NAMES = {"readme.md", "constitution.md"}
OPTIONAL_PACK_RULES = {"econ": ("CA601", "CA602")}


@dataclass(frozen=True)
class Skip:
    rule: str
    entry: str
    reason: str
    detail: str


def _entries(views):
    return getattr(views, "class_entries", views)


def _ca_entries(views):
    return getattr(views, "ca_entries", _entries(views))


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


def _index(entries) -> dict[str, object]:
    index: dict[str, object] = {}
    for entry in entries:
        if entry.parse_error or not isinstance(entry.id, str) or not entry.id:
            continue
        index.setdefault(entry.id, entry)
    return index


def _edges(entry, relation: str) -> list:
    return list(entry.edges_of(relation)) if hasattr(entry, "edges_of") else []


def _valid_flows(entries, index, line: str) -> list:
    """PE005/PE006 会走到的那部分流水：端点都在索引、定量腿完整。"""
    flows = []
    for entry in entries:
        meta = entry.meta
        if meta.get("type") != "flow" or meta.get("line") != line:
            continue
        if not isinstance(entry.id, str) or not entry.id:
            continue
        source = meta.get("from")
        target = meta.get("to")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        if source not in index or target not in index:
            continue
        if not isinstance(meta.get("what"), str) or not meta["what"].strip():
            continue
        if not _is_finite_number(meta.get("amount")):
            continue
        if not isinstance(meta.get("unit"), str) or not meta["unit"].strip():
            continue
        if flow_schema_errors(entry):
            continue
        flows.append(entry)
    return flows


def _bad_specs(mapping) -> list[str]:
    if not isinstance(mapping, dict):
        return []
    bad = []
    for what, spec in mapping.items():
        if not isinstance(what, str):
            continue
        if (not isinstance(spec, dict)
                or not _is_finite_number(spec.get("amount"))
                or not isinstance(spec.get("unit"), str)
                or not spec["unit"].strip()):
            bad.append(what)
    return bad


def _missing_layer(entries, index, skips: list[Skip]) -> None:
    for entry in entries:
        if entry.meta.get("load_bearing") is not True:
            continue
        layer = entry.meta.get("layer")
        if isinstance(layer, str) and layer in LAYER_INDEX:
            continue
        deps = [edge for edge in _edges(entry, "depends_on")
                if edge.target in index and edge.attrs.get("kind") in KIND_INITIAL_SET]
        if deps:
            _add(skips, "CA501", entry.rel, "missing_layer",
                 "load_bearing 条目的 layer 缺失/非法；CA501 无共同层级可比较")
        _add(skips, "CA503", entry.rel, "missing_layer",
             "load_bearing 条目的 layer 缺失/非法；CA503 无法判断是否承重墙")


def _missing_quantitative(entries, index, skips: list[Skip]) -> None:
    logistics = _valid_flows(entries, index, "logistics")
    for entry in entries:
        if not isinstance(entry.id, str) or entry.meta.get("type") == "flow":
            continue
        demand = entry.meta.get("demand")
        rising = any(flow.meta.get("from") == entry.id
                     and flow.meta.get("what") in ("tax", "tribute")
                     and flow.meta.get("trend") == "rising"
                     for flow in logistics)
        bad = _bad_specs(demand)
        if rising and (not isinstance(demand, dict) or bad):
            _add(skips, "PE006", entry.rel, "missing_quantitative",
                 "有 rising 税/贡抽取，但 demand 缺失或定量形状坏；PE006 对该项未判")
        if isinstance(demand, dict) and bad:
            _add(skips, "PE010", entry.rel, "missing_quantitative",
                 f"demand 的 {', '.join(sorted(bad))} 定量形状坏；PE010 跳过该项")


def _dangling(entries, index, skips: list[Skip]) -> None:
    for relation, rules in (("extracts", ("PE001", "PE005")),
                            ("owes", ("PE009",))):
        for entry in entries:
            for edge in _edges(entry, relation):
                target = edge.target
                if not isinstance(target, str) or target in index:
                    continue
                for rule in rules:
                    _add(skips, rule, entry.rel, "dangling_target",
                         f"{relation} 目标 {target} 不在条目索引；"
                         "规则让位（CA401 已报悬空）")


def _unscanned(root, entries) -> list[str]:
    if root is None:
        return []
    root = Path(root)
    scanned = {entry.rel for entry in entries}
    found = []
    for path in sorted(root.rglob("*.md")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        parts = rel.parts
        if parts and parts[0] in SKIP_DIRS:
            continue
        if parts and parts[0] in ENTRY_DIRS:
            continue
        if path.name.lower() in NON_CARD_NAMES:
            continue
        rel_text = rel.as_posix()
        if rel_text in scanned:
            continue
        found.append(rel_text)
    return found


def _not_enabled(packs, disabled) -> list[dict]:
    selected = {pack.name for pack in packs}
    pack_of = {rule.id: pack.name for pack in packs for rule in pack.rules}
    items = []
    if "econ" not in selected and "core-ca" in selected:
        items.append({"pack": "econ",
                      "rules": list(OPTIONAL_PACK_RULES["econ"])})
    if disabled:
        grouped: dict[str, list[str]] = {}
        for rule in sorted(disabled):
            grouped.setdefault(pack_of.get(rule, "rules"), []).append(rule)
        items.extend({"pack": pack, "rules": rules}
                     for pack, rules in sorted(grouped.items()))
    return sorted(items, key=lambda item: item["pack"])


def analyze_coverage(views, packs, disabled, root=None) -> dict:
    """统计八类「规则没机会执行」的跳过；不调用任何 Finding emit。"""
    disabled = set(disabled or ())
    entries = [entry for entry in _entries(views) if not entry.parse_error]
    ca_entries = [entry for entry in _ca_entries(views) if not entry.parse_error]
    index = _index(entries)
    ca_index = _index(ca_entries)
    selected = {pack.name for pack in packs}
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

    if "core-ca" in selected:
        _missing_layer(ca_entries, ca_index, skips)
    if "pe" in selected:
        _missing_quantitative(entries, index, skips)
        _dangling(entries, index, skips)

    unscanned = _unscanned(root if root is not None else getattr(views, "root", None),
                           entries)
    for rel in unscanned:
        _add(skips, "", rel, "out_of_scan_scope",
             "不在条目扫描范围，整卡未读")

    skips = [skip for skip in skips if skip.rule not in disabled]
    for rule in sorted(disabled):
        _add(skips, rule, "", "pack_disabled",
             f"规则被 rules: off 关闭；未执行 {rule}")

    rules = sorted({rule.id for pack in packs for rule in pack.rules})
    counts = Counter(skip.reason for skip in skips)
    return {
        "entries_read": len(entries),
        "rules_selected": rules,
        "skips": [asdict(skip) for skip in skips],
        "skip_counts": {reason: counts.get(reason, 0) for reason in sorted(REASONS)},
        "not_enabled": _not_enabled(packs, disabled),
        "unscanned_files": unscanned,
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
    else:
        for reason in sorted(REASONS):
            if counts.get(reason):
                label = REASON_LABELS.get(reason, reason)
                lines.append(f"  {label}（{reason}）: {counts[reason]}")
        by_reason = {}
        for skip in report["skips"]:
            by_reason.setdefault(skip["reason"], []).append(skip)
        for reason in sorted(by_reason):
            for skip in by_reason[reason]:
                rule = skip["rule"] or "文件"
                lines.append(f"  [{rule}] {skip['entry']}: {skip['detail']}")
    if report.get("unscanned_files"):
        lines.append("")
        lines.append("未读文件（不在扫描范围）：")
        for rel in report["unscanned_files"]:
            lines.append(f"  {rel}")
    if report.get("not_enabled"):
        lines.append("")
        lines.append("未启用：")
        for item in report["not_enabled"]:
            lines.append(f"  {item['pack']}: {', '.join(item['rules'])}")
    return "\n".join(lines)
