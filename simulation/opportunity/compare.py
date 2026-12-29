"""有限前缀双向比较、分层差异与最早反例、条件记录覆盖核对；只供研究侧使用。"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType

from simulation.runtime.serde import canonical_json

from .records import thaw_json, _freeze_json

COMPARE_STATUSES = ("consistent", "different", "unproven")
DEFAULT_LAYER_FIELDS = {
    "decision": ("actor", "controller", "visible_experience", "tryable_actions", "window"),
    "consequence": ("feedback", "resources", "costs", "duty_changes", "successors"),
    "order": ("order",),
    "archive": ("archive",),
}

_MISSING = object()


def _get_path(record, dotted_path):
    node = record
    for part in dotted_path.split("."):
        if isinstance(node, MappingProxyType):
            if part not in node:
                return _MISSING
            node = node[part]
        elif isinstance(node, dict):
            if part not in node:
                return _MISSING
            node = node[part]
        else:
            return _MISSING
    return node


def _time_sort_key(t):
    if isinstance(t, (int, float)) and not isinstance(t, bool):
        return (0, t)
    return (1, str(t))


@dataclass(frozen=True)
class Counterexample:
    """最早反例（研究侧专用）：受影响主体、时点、动作前缀、差异字段、两侧值、条件与规则版本。"""

    subject: str
    time: object
    prefix: tuple
    field: str
    left: object
    right: object
    conditions: object
    rule_version: object
    layer: str = ""

    def __post_init__(self):
        object.__setattr__(self, "prefix", tuple(self.prefix))
        object.__setattr__(self, "left", _freeze_json(self.left))
        object.__setattr__(self, "right", _freeze_json(self.right))
        object.__setattr__(self, "conditions", _freeze_json(self.conditions))

    def to_dict(self) -> dict:
        return {
            "subject": self.subject, "time": self.time, "prefix": list(self.prefix),
            "field": self.field, "left": thaw_json(self.left), "right": thaw_json(self.right),
            "conditions": thaw_json(self.conditions), "rule_version": self.rule_version,
            "layer": self.layer,
        }


@dataclass(frozen=True)
class LayeredComparison:
    status: str
    reason: str
    layer_counts: MappingProxyType
    missing_keys: tuple
    extra_keys: tuple
    duplicate_keys: tuple
    matched_count: int
    reference_count: int
    candidate_count: int
    counterexamples: tuple
    unverified_count: int = 0

    @property
    def first_counterexample(self):
        return self.counterexamples[0] if self.counterexamples else None

    def to_dict(self) -> dict:
        return {
            "status": self.status, "reason": self.reason, "layer_counts": thaw_json(self.layer_counts),
            "missing_keys": list(self.missing_keys), "extra_keys": list(self.extra_keys),
            "duplicate_keys": list(self.duplicate_keys), "matched_count": self.matched_count,
            "reference_count": self.reference_count, "candidate_count": self.candidate_count,
            "counterexamples": [c.to_dict() for c in self.counterexamples],
            "unverified_count": self.unverified_count,
        }


def compare_records(ref_records, cand_records, *, key_field="key", layer_fields=None,
                    conditions_field="conditions", rule_version_field="rule_version",
                    label_field="prefix", subject_field="subject", time_field="time",
                    unproven=False, unproven_reason="", unverified_count=0, key_fn=None) -> LayeredComparison:
    """双向比较记录集：既查缺失机会也查多出机会；分层计数并给出按时间排序的最早反例。

    layer_counts 每层统计在该层有任一字段差异的记录数；missing/extra 记录计入 decision 层。
    """
    layers = dict(layer_fields or DEFAULT_LAYER_FIELDS)
    refs, cands = {}, {}
    dup_keys = set()
    kf = key_fn if key_fn is not None else (lambda r: r[key_field])
    for r in ref_records:
        k = kf(r)
        if k in refs:
            dup_keys.add(k)
        refs[k] = r
    for r in cand_records:
        k = kf(r)
        if k in cands:
            dup_keys.add(k)
        cands[k] = r

    missing = sorted(set(refs) - set(cands), key=str)
    extra = sorted(set(cands) - set(refs), key=str)
    counterexamples = []
    layer_touched = {name: set() for name in layers}
    layer_touched.setdefault("decision", set())

    def make_ce(rec, field_name, left_val, right_val, layer):
        raw_prefix = _get_path(rec, label_field)
        prefix = tuple(raw_prefix) if isinstance(raw_prefix, (list, tuple)) else (str(raw_prefix),)
        raw_conds = _get_path(rec, conditions_field)
        conditions = thaw_json(raw_conds) if raw_conds is not _MISSING else {}
        rv = _get_path(rec, rule_version_field)
        return Counterexample(
            subject=str(_get_path(rec, subject_field) if _get_path(rec, subject_field) is not _MISSING else ""),
            time=_get_path(rec, time_field) if _get_path(rec, time_field) is not _MISSING else None,
            prefix=prefix, field=field_name,
            left=thaw_json(left_val) if left_val is not _MISSING else None,
            right=thaw_json(right_val) if right_val is not _MISSING else None,
            conditions=conditions, rule_version=rv if rv is not _MISSING else None, layer=layer)

    for k in missing:
        r = refs[k]
        counterexamples.append(make_ce(r, "missing_record", "present", "absent", "decision"))
        layer_touched["decision"].add(("missing", k))
    for k in extra:
        r = cands[k]
        counterexamples.append(make_ce(r, "extra_record", "absent", "present", "decision"))
        layer_touched["decision"].add(("extra", k))

    matched = 0
    for k in sorted(set(refs) & set(cands), key=str):
        r, c = refs[k], cands[k]
        matched += 1
        for layer, paths in layers.items():
            layer_diff = False
            for dotted in paths:
                lv, cv = _get_path(r, dotted), _get_path(c, dotted)
                if lv is _MISSING and cv is _MISSING:
                    continue
                if lv != cv:
                    layer_diff = True
                    counterexamples.append(make_ce(r, dotted, lv, cv, layer))
            if layer_diff:
                layer_touched[layer].add(("diff", k))

    for dk in sorted(dup_keys):
        src = refs.get(dk) or cands.get(dk)
        counterexamples.append(make_ce(src, "key", "unique", "duplicated", "decision"))
        layer_touched["decision"].add(("dup", dk))

    counterexamples.sort(key=lambda ce: (_time_sort_key(ce.time), tuple(str(x) for x in ce.prefix), ce.field))

    layer_counts = {name: len(layer_touched.get(name, ())) for name in layers}
    for extra_layer, touched in layer_touched.items():
        layer_counts[extra_layer] = len(touched)

    if unproven or unproven_reason or unverified_count:
        status = "unproven"
        reason = unproven_reason or (f"存在 {unverified_count} 个未计算前缀/分支" if unverified_count else "")
    elif counterexamples:
        status, reason = "different", ""
    else:
        status, reason = "consistent", ""

    return LayeredComparison(status=status, reason=reason,
                             layer_counts=MappingProxyType(layer_counts),
                             missing_keys=tuple(missing), extra_keys=tuple(extra),
                             duplicate_keys=tuple(sorted(dup_keys)), matched_count=matched,
                             reference_count=len(refs), candidate_count=len(cands),
                             counterexamples=tuple(counterexamples),
                             unverified_count=unverified_count)


@dataclass(frozen=True)
class PrefixExpansion:
    records: tuple
    expanded_count: int
    next_calls: int
    unverified_count: int
    complete: bool


def expand_prefix_tree(adapter, *, prefix_budget=None) -> PrefixExpansion:
    """有限前缀 BFS 展开；共享前缀预算耗尽后不扩展后继，剩余分支如实标为未验证。

    adapter 需提供 roots(), is_terminal(state), next_states(state), key(state), record_for(state)。
    """
    if prefix_budget is not None and (isinstance(prefix_budget, bool) or not isinstance(prefix_budget, int) or prefix_budget < 0):
        raise ValueError(f"prefix_budget 必须是非负整数或 None：{prefix_budget!r}")
    queue = list(adapter.roots())
    records = []
    expanded = 0
    next_calls = 0
    unverified = 0
    while queue:
        state = queue.pop(0)
        if prefix_budget is not None and expanded >= prefix_budget:
            unverified = len(queue) + 1
            break
        records.append(adapter.record_for(state))
        expanded += 1
        if not adapter.is_terminal(state):
            next_calls += 1
            queue.extend(adapter.next_states(state))
    return PrefixExpansion(tuple(records), expanded, next_calls, unverified, unverified == 0)


@dataclass(frozen=True)
class CoverageCheck:
    ok: bool
    compatible_count: int
    incompatible_count: int
    records_count: int
    mismatches: tuple

    def to_dict(self) -> dict:
        return {"ok": self.ok, "compatible_count": self.compatible_count,
                "incompatible_count": self.incompatible_count, "records_count": self.records_count,
                "mismatches": thaw_json(self.mismatches)}


def _plain_assignment(assignment):
    out = {}
    for key, value in dict(assignment).items():
        k = key.key() if hasattr(key, "key") else str(key)
        out[k] = thaw_json(_freeze_json(value))
    return out


def verify_condition_coverage(records, compatible_worlds, *, matches_fn, incompatible_worlds=(), label_of=None) -> CoverageCheck:
    """核对条件记录对相容世界恰好覆盖一次、非法世界命中 0 次、且无孤儿记录。

    返回 mismatches 每项都含 assignment（完整赋值）、path（路径标签）与 hits（命中次数）。
    """
    records = tuple(records)
    compat = tuple(compatible_worlds)
    incompat = tuple(incompatible_worlds)
    mismatches = []

    def label_for(a, index):
        return str(label_of(a)) if label_of is not None else f"world-{index}:{canonical_json(_plain_assignment(a))}"

    hit_any = [0] * len(records)
    for idx, a in enumerate(compat):
        hits_per = [bool(matches_fn(r, a)) for r in records]
        hits = sum(1 for h in hits_per if h)
        for i, h in enumerate(hits_per):
            if h:
                hit_any[i] += 1
        if hits != 1:
            mismatches.append({
                "kind": "missing" if hits == 0 else "duplicate",
                "assignment": _plain_assignment(a), "path": label_for(a, idx),
                "hits": hits, "expected_hits": 1,
            })
    for idx, a in enumerate(incompat):
        hits = sum(1 for r in records if matches_fn(r, a))
        if hits != 0:
            mismatches.append({
                "kind": "illegal-covered",
                "assignment": _plain_assignment(a), "path": label_for(a, len(compat) + idx),
                "hits": hits, "expected_hits": 0,
            })
    for i, hits in enumerate(hit_any):
        if hits == 0:
            r = records[i]
            raw_fixed = getattr(r, "fixed", {})
            mismatches.append({
                "kind": "orphan-record",
                "assignment": _plain_assignment(raw_fixed) if isinstance(raw_fixed, dict) or isinstance(raw_fixed, MappingProxyType) else {},
                "path": f"record-{i}",
                "hits": 0, "expected_hits": 1,
            })
    return CoverageCheck(ok=not mismatches, compatible_count=len(compat), incompatible_count=len(incompat),
                         records_count=len(records), mismatches=tuple(mismatches))


def compare_opportunity_fields(left, right, fields=("quantifier", "completion", "premise_verdict", "metrics")) -> tuple:
    """比较两条机会记录指定语义字段，返回发生差异的字段名元组（研究侧）。"""
    return tuple(name for name in fields if getattr(left, name) != getattr(right, name))


@dataclass(frozen=True)
class UniformPolicyCheck:
    uniform: bool
    counterexample: object = None

    def to_dict(self) -> dict:
        return {"uniform": self.uniform, "counterexample": thaw_json(self.counterexample)}


def check_uniform_policy_consistency(rows) -> UniformPolicyCheck:
    """核对同一套办法的一致性：相同可见经历键是否总给出相同选择；反例给出两个世界、选择与正确目的地。"""
    seen = {}
    rows = list(rows)
    for row in rows:
        obs_key = canonical_json(thaw_json(_freeze_json(row["observation"])))
        choice_key = canonical_json(thaw_json(_freeze_json(row["choice"])))
        if obs_key in seen:
            prev = seen[obs_key]
            if prev["choice_key"] != choice_key:
                ce = {
                    "observation": thaw_json(_freeze_json(row["observation"])),
                    "left_world": prev["world"], "right_world": row["world"],
                    "left_choice": thaw_json(_freeze_json(prev["choice"])),
                    "right_choice": thaw_json(_freeze_json(row["choice"])),
                    "left_correct": prev.get("correct"), "right_correct": row.get("correct"),
                }
                return UniformPolicyCheck(False, MappingProxyType(ce))
        else:
            seen[obs_key] = {"choice_key": choice_key, "choice": row["choice"],
                             "world": row.get("world"), "correct": row.get("correct")}
    return UniformPolicyCheck(True, None)
