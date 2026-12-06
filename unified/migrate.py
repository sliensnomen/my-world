"""双源迁移：确定性冲突计划与 resolutions 校验（默认只读）。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from judges.cl.model import Entry as ClassEntry
from judges.cl.model import PERSONAL_RELATIONS
from judges.cl.structure import scan
from store import model as store_model
from store.model import LEGACY_RELATION_FIELDS, RELATIONS_FIELD
from store.parse import RawEntry, canonical_relation_name, read_frontmatter

from unified.config import ConfigError, detect_profile
from unified.model import scan_sources

RELATION_FIELDS = frozenset(LEGACY_RELATION_FIELDS) | frozenset(PERSONAL_RELATIONS) | {
    RELATIONS_FIELD,
}
BODY_FIELD = "body"


class _MigrationEntry(store_model.Entry):
    """契约级关系口径：迁移比较不采用任一引擎更严的 depends_on 要求。"""

    depends_on_requires_annotations = False
    rename_near_miss_edges = False


@dataclass(frozen=True)
class FieldConflict:
    entry_id: str
    field: str
    canon_value: object
    class_value: object


@dataclass(frozen=True)
class MigrationPlan:
    cards: dict[str, dict[str, RawEntry | None]]
    conflicts: tuple[FieldConflict, ...]
    required_actions: dict[str, str]


def _require_profile(root: Path, expected: str) -> None:
    if not root.is_dir():
        raise ConfigError(f"{root} 不是目录")
    actual = detect_profile(root)
    if actual != expected:
        raise ConfigError(f"{root} 的 profile 是 {actual}，迁移输入需要 {expected}")


def _unique_index(entries: list[RawEntry], side: str, root: Path) -> dict[str, RawEntry]:
    index: dict[str, RawEntry] = {}
    for entry in entries:
        if entry.parse_error or not entry.id:
            continue
        if entry.id in index:
            raise ConfigError(
                f"{side} 世界 {root} 内 id `{entry.id}` 重复："
                f"{index[entry.id].rel} 与 {entry.rel}")
        index[entry.id] = entry
    return index


def _edge_signature(edges) -> tuple:
    return tuple(sorted(
        (edge.type, edge.target,
         tuple(sorted(edge.attrs.items(), key=lambda item: item[0])))
        for edge in edges))


def _relation_signature(raw: RawEntry, field: str) -> tuple:
    if field in PERSONAL_RELATIONS:
        edges, _errors = raw.as_entry(ClassEntry).edges
        edges = [edge for edge in edges if edge.type == field]
    elif field == RELATIONS_FIELD:
        edges = raw.as_entry(_MigrationEntry).canonical_relations[0]
    else:
        want = canonical_relation_name(field)
        edges = [edge for edge in raw.as_entry(_MigrationEntry).named_relations[0]
                 if edge.type == want]
    return _edge_signature(edges)


def _field_conflicts(entry_id: str, canon: RawEntry,
                     classes: RawEntry) -> list[FieldConflict]:
    fields = (set(canon.meta) | set(classes.meta)) - {"id"}
    fields.add(BODY_FIELD)
    conflicts: list[FieldConflict] = []
    for field in sorted(fields):
        if field == BODY_FIELD:
            if canon.body == classes.body:
                continue
            conflicts.append(FieldConflict(entry_id, field, canon.body, classes.body))
            continue
        if field not in canon.meta or field not in classes.meta:
            continue
        if field in RELATION_FIELDS:
            same = (_relation_signature(canon, field)
                    == _relation_signature(classes, field))
        else:
            same = canon.meta[field] == classes.meta[field]
        if not same:
            conflicts.append(FieldConflict(
                entry_id, field, canon.meta[field], classes.meta[field]))
    return conflicts


def build_migration_plan(canon_root: Path, class_root: Path) -> MigrationPlan:
    """按 id 对齐两个旧世界；源内重复 id 直接拒绝，单方卡原样入计划。"""
    canon_root = Path(canon_root).resolve()
    class_root = Path(class_root).resolve()
    _require_profile(canon_root, "legacy-ca")
    _require_profile(class_root, "legacy-class")

    canon_entries = list(scan_sources(canon_root).raw_entries)
    class_entries, _class_index = scan(class_root, read_frontmatter, "codex")
    canon_index = _unique_index(canon_entries, "CA", canon_root)
    class_index = _unique_index(class_entries, "class", class_root)

    cards = {
        entry_id: {"canon": canon_index.get(entry_id),
                   "class": class_index.get(entry_id)}
        for entry_id in sorted(set(canon_index) | set(class_index))
    }
    conflicts: list[FieldConflict] = []
    required_actions: dict[str, str] = {}
    for entry_id, card in cards.items():
        canon, classes = card["canon"], card["class"]
        if canon is None or classes is None:
            continue
        required_actions[entry_id] = "merge"
        conflicts.extend(_field_conflicts(entry_id, canon, classes))
    return MigrationPlan(cards=cards, conflicts=tuple(conflicts),
                         required_actions=required_actions)


def _known_fields(card: dict[str, RawEntry | None]) -> set[str]:
    fields = {BODY_FIELD}
    for raw in card.values():
        if raw is not None:
            fields.update(raw.meta)
    fields.discard("id")
    return fields


def load_resolutions(path: Path) -> dict:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path} 解析失败: {exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} 顶层必须是映射")
    extra = sorted(set(data) - {"entries"})
    if extra:
        raise ConfigError(f"{path} 包含未知键: {extra}")
    entries = data.get("entries", {})
    if not isinstance(entries, dict):
        raise ConfigError(f"{path} 的 entries 必须是映射")
    return {"entries": entries}


def validate_resolutions(plan: MigrationPlan, resolutions: dict) -> None:
    """共有 id 必须 action: merge；冲突字段必须显式选源；union 只限关系字段。"""
    if not isinstance(resolutions, dict):
        raise ConfigError("resolutions 必须是映射")
    entries = resolutions.get("entries")
    if not isinstance(entries, dict):
        raise ConfigError("resolutions 缺少 entries 映射")

    unknown = sorted(set(entries) - set(plan.cards))
    if unknown:
        raise ConfigError(f"resolutions 含未知条目 id: {unknown}")

    # 先查「共有 id 有没有 action」：这是能否开始合并的前提，比缺字段更早暴露。
    for entry_id, action in plan.required_actions.items():
        spec = entries.get(entry_id)
        if not isinstance(spec, dict) or spec.get("action") != action:
            raise ConfigError(
                f"共有 id `{entry_id}` 缺少 action: merge"
                "（两条来源记录必须显式确认合并）")

    for entry_id, spec in entries.items():
        if not isinstance(spec, dict):
            raise ConfigError(f"条目 `{entry_id}` 的 resolution 必须是映射")
        extra = sorted(set(spec) - {"action", "fields"})
        if extra:
            raise ConfigError(f"条目 `{entry_id}` 含未知键: {extra}")
        if (entry_id not in plan.required_actions
                and "action" in spec and spec["action"] != "merge"):
            raise ConfigError(f"条目 `{entry_id}` 的 action 非法: {spec['action']!r}")

        fields = spec.get("fields", {})
        if not isinstance(fields, dict):
            raise ConfigError(f"条目 `{entry_id}` 的 fields 必须是映射")
        known = _known_fields(plan.cards[entry_id])
        for field, choice in fields.items():
            if field not in known:
                raise ConfigError(f"条目 `{entry_id}` 的未知字段: {field}")
            if choice not in ("canon", "class", "union"):
                raise ConfigError(
                    f"条目 `{entry_id}` 字段 `{field}` 的非法 resolution: {choice!r}")
            if choice == "union" and field not in RELATION_FIELDS:
                raise ConfigError(
                    f"条目 `{entry_id}` 字段 `{field}` 不接受 union"
                    "（只有关系字段可选 union）")

    for conflict in plan.conflicts:
        spec = entries.get(conflict.entry_id)
        fields = spec.get("fields", {}) if isinstance(spec, dict) else {}
        if conflict.field not in fields:
            raise ConfigError(
                f"共有 id `{conflict.entry_id}` 的冲突字段 "
                f"`{conflict.field}` 缺少 resolution")
