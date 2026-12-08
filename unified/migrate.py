"""双源迁移：确定性冲突计划与 resolutions 校验（默认只读）。"""
from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from judges.cl.model import Entry as ClassEntry
from judges.cl.model import PERSONAL_RELATIONS
from judges.cl.structure import scan
from store import model as store_model
from store.model import LEGACY_RELATION_FIELDS, RELATIONS_FIELD
from store.parse import ID_RE, RawEntry, canonical_relation_name, read_frontmatter

from unified.audit import run_unified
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
    canon_root: Path = Path(".")
    class_root: Path = Path(".")


@dataclass
class MigrationResult:
    output: Path
    remaining_findings: list
    report: dict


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
        if not isinstance(entry.id, str) or not ID_RE.match(entry.id):
            raise ConfigError(
                f"{side} 世界 {root} 的条目 {entry.rel} 含非法 id `{entry.id}`"
                "（仅允许小写字母/数字/连字符）")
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
                         required_actions=required_actions,
                         canon_root=canon_root, class_root=class_root)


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


def _freeze(value):
    if isinstance(value, dict):
        return tuple(sorted((str(key), _freeze(item)) for key, item in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _item_key(field: str, item):
    """union 去重键：同一关系、同一目标、同一注解只保留一次。"""
    if isinstance(item, str):
        return ("id", item, ())
    if isinstance(item, dict):
        if field == RELATIONS_FIELD:
            type_ = item.get("type")
            if isinstance(type_, str):
                type_ = canonical_relation_name(type_)
            return (type_, item.get("target"),
                    _freeze({key: value for key, value in item.items()
                             if key not in ("type", "target")}))
        return (canonical_relation_name(field), item.get("id"),
                _freeze({key: value for key, value in item.items() if key != "id"}))
    return ("value", _freeze(item))


def _union_field(field: str, canon: RawEntry, classes: RawEntry) -> list:
    left = canon.meta.get(field)
    right = classes.meta.get(field)
    if not isinstance(left, list) or not isinstance(right, list):
        raise ConfigError(f"字段 `{field}` 的 union 需要两边都是列表")
    out, seen = [], set()
    for item in [*left, *right]:
        key = _item_key(field, item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _order_meta(entry_id: str, meta: dict) -> dict:
    ordered = {"id": entry_id}
    for key in sorted(set(meta) - {"id"}):
        ordered[key] = meta[key]
    return ordered


def _merged_card(entry_id: str, card: dict[str, RawEntry | None],
                 choices: dict[str, str]) -> tuple[dict, str]:
    canon, classes = card["canon"], card["class"]
    if canon is None:
        return _order_meta(entry_id, dict(classes.meta)), classes.body
    if classes is None:
        return _order_meta(entry_id, dict(canon.meta)), canon.body

    meta: dict = {}
    for field in sorted((set(canon.meta) | set(classes.meta)) - {"id"}):
        in_canon = field in canon.meta
        in_class = field in classes.meta
        if in_canon and not in_class:
            meta[field] = canon.meta[field]
        elif in_class and not in_canon:
            meta[field] = classes.meta[field]
        elif canon.meta[field] == classes.meta[field]:
            meta[field] = canon.meta[field]
        else:
            choice = choices[field]  # validate_resolutions 已保证存在
            if choice == "union":
                meta[field] = _union_field(field, canon, classes)
            elif choice == "canon":
                meta[field] = canon.meta[field]
            else:
                meta[field] = classes.meta[field]

    if canon.body == classes.body:
        body = canon.body
    else:
        body = canon.body if choices["body"] == "canon" else classes.body
    return _order_meta(entry_id, meta), body


def _class_config(plan: MigrationPlan) -> dict:
    path = plan.class_root / "classlint.yaml"
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path} 解析失败: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} 顶层必须是映射")
    return data


def _copy_single(staging: Path, candidates: list[tuple[str, Path]]) -> None:
    """同名治理文件只允许一个来源；两处内容不同就报错，不静默选边。"""
    present = [(name, path) for name, path in candidates if path.is_file()]
    if not present:
        return
    if len(present) > 1:
        first = present[0][1].read_bytes()
        for name, path in present[1:]:
            if path.read_bytes() != first:
                raise ConfigError(
                    f"两个源世界的 {name} 内容不同，需人工合并后再迁移")
    shutil.copyfile(present[0][1], staging / present[0][0])


def _write_unified_tree(plan: MigrationPlan, resolutions: dict, staging: Path) -> None:
    config = _class_config(plan)
    rules = config.get("rules", {})
    if not isinstance(rules, dict):
        raise ConfigError("classlint.yaml 的 rules 必须是映射")
    name = config.get("name", "")
    if not isinstance(name, str):
        raise ConfigError("classlint.yaml 的 name 必须是字符串")

    econ_sources = [("econ.yaml", root / "econ.yaml")
                    for root in (plan.canon_root, plan.class_root)]
    packs = ["core-ca", "core-cl", "pe"]
    if any(path.is_file() for _name, path in econ_sources):
        packs.append("econ")
    manifest = {
        "model": "unified",
        "layout": "entries",
        "packs": packs,
        "name": name,
        "rules": rules,
        "aliases": "entities.yaml",
    }
    (staging / "world.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8")

    _copy_single(staging, [("CONSTITUTION.md", plan.canon_root / "CONSTITUTION.md"),
                           ("CONSTITUTION.md", plan.class_root / "CONSTITUTION.md")])
    _copy_single(staging, [("econ.yaml", plan.canon_root / "econ.yaml"),
                           ("econ.yaml", plan.class_root / "econ.yaml")])
    _copy_single(staging, [
        ("entities.yaml", plan.class_root / "codex" / "entities.yaml"),
        ("entities.yaml", plan.canon_root / "entities.yaml"),
    ])

    entries_dir = staging / "entries"
    entries_dir.mkdir()
    for entry_id, card in plan.cards.items():
        if not isinstance(entry_id, str) or not ID_RE.match(entry_id):
            raise ConfigError(f"迁移输出含非法条目 id `{entry_id}`，拒绝写入")
        spec = resolutions["entries"].get(entry_id, {})
        meta, body = _merged_card(entry_id, card, spec.get("fields", {}))
        (entries_dir / f"{entry_id}.md").write_text(
            "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
            + "---\n" + body,
            encoding="utf-8")


def write_unified(plan: MigrationPlan, resolutions: dict,
                  output_root: Path) -> MigrationResult:
    """只在全部冲突已解决时原子写出统一世界；源世界只读，输出目录不得非空。"""
    validate_resolutions(plan, resolutions)
    output = Path(output_root).resolve()
    if output.exists():
        if not output.is_dir():
            raise ConfigError(f"输出路径不是目录: {output}")
        if any(output.iterdir()):
            raise ConfigError(f"输出目录非空，拒绝覆盖: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(
        prefix=f".{output.name}.migrate-", dir=output.parent))
    try:
        _write_unified_tree(plan, resolutions, staging)
        result = run_unified(staging)
        remaining = [finding for finding in result.findings
                     if finding.level == "error"]
        levels = {level: sum(1 for finding in result.findings
                             if finding.level == level)
                  for level in ("error", "warning", "info")}
        report = {
            "entries": len(plan.cards),
            "shared": len(plan.required_actions),
            "conflicts": len(plan.conflicts),
            "findings": levels,
            "rules_disabled": sorted(result.disabled),
        }
        if output.exists():
            output.rmdir()
        staging.rename(output)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return MigrationResult(output=output, remaining_findings=remaining,
                           report=report)
