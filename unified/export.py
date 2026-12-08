"""统一世界的导出：CA 导出形状 + class facets + 个人关系边 + manifest 配置。"""
from __future__ import annotations

import hashlib
from datetime import date, datetime
from pathlib import Path

import canonlint
from classlint import classlint as class_engine
from judges.cl.mentions import body_mentions, load_entity_aliases
from judges.cl.model import ConfigError as ClassConfigError
from judges.cl.model import PERSONAL_RELATIONS

from unified.audit import run_unified
from unified.config import ConfigError, MANIFEST_NAME

# classlint 侧特有、CA 导出条目里没有原样透出的字段。`when`/`from`/`to` 等虽然
# 已在条目顶层出现，但 facet 是 class 引擎的完整视图，保留它们让前端不必区分来源。
CLASS_FACET_FIELDS = (
    "line", "from", "to", "what", "amount", "unit", "supply_radius",
    "radius_unit", "delay", "needs", "trend", "when", "demand",
    "population", "surplus", "at", "text", "affects", "begin", "end",
    "change", "before", "after", "source", "note",
    "kin", "allegiance", "bond", "affinity", "history",
)


def config_fingerprint(root: Path) -> str:
    """manifest 内容的稳定指纹：world.yaml 一变，HTTP 导出缓存必须失效。"""
    path = Path(root) / MANIFEST_NAME
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _facet_value(value):
    """facet 是 JSON 数据：YAML 解析出的日期要变成文本（class 引擎也按 default=str）。"""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _facet_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_facet_value(item) for item in value]
    return value


def facets_for_entry(raw, class_entry, aliases: dict[str, str]) -> dict:
    meta = {key: _facet_value(raw.meta[key])
            for key in CLASS_FACET_FIELDS if key in raw.meta}
    return {"meta": meta, "mentions": body_mentions(raw.body, aliases)}


def _personal_edges(class_entry) -> list:
    edges, _errors = class_entry.edges
    return [edge for edge in edges if edge.type in PERSONAL_RELATIONS]


def _rebuild_relation_views(data: dict) -> None:
    relations = [edge for entry in data["entries"] for edge in entry["relations"]]
    known = {entry["id"] for entry in data["entries"] if entry["id"]}
    dangling = [
        {
            "source": edge["source"], "type": edge["type"],
            "target": edge["target"],
            "reason": ("world-ref" if canonlint.WORLD_REF_RE.match(edge["target"])
                       else "missing-id"),
        }
        for edge in relations if edge["target"] not in known
    ]
    data["relations"] = relations
    data["dangling"] = dangling
    data["counts"]["relations"] = len(relations)
    data["counts"]["dangling"] = len(dangling)
    data["vocabularies"]["relation_types"] = canonlint._counts(
        edge["type"] for entry in data["entries"] if not entry["parse_error"]
        for edge in entry["relations"])


def export_unified(root: Path, impact_ids: list[str] | tuple[str, ...] = (),
                   dup_threshold: float = 0.85) -> dict:
    """统一世界 → 自描述数据集：CA 的条目/判定 + class 的 facets 与个人关系。"""
    root = Path(root)
    result = run_unified(root, dup_threshold, impact_ids)
    data = canonlint.build_export(result.views.ca_entries, result.findings,
                                  result.reports, root,
                                  index=result.views.ca_index)

    config = result.views.sources.config
    try:
        aliases = load_entity_aliases(
            root, result.views.class_index, root / config.aliases)
    except ClassConfigError as exc:
        raise ConfigError(str(exc)) from exc
    by_path = {entry.rel: entry for entry in result.views.class_entries}
    data["facets"] = {
        raw.rel: facets_for_entry(raw, by_path.get(raw.rel), aliases)
        for raw in result.views.sources.raw_entries
    }

    entries = {entry["path"]: entry for entry in data["entries"]}
    for class_entry in result.views.class_entries:
        if class_entry.id is None or class_entry.parse_error:
            continue
        personal = _personal_edges(class_entry)
        target = entries.get(class_entry.rel)
        if not personal or target is None:
            continue
        target["relations"].extend({
            "source": class_entry.id, "type": edge.type,
            "target": edge.target, **edge.attrs,
        } for edge in personal)
    _rebuild_relation_views(data)

    data["classlint_version"] = class_engine.VERSION
    data["packs"] = [pack.name for pack in result.packs]
    data["rules_disabled"] = sorted(result.disabled)
    data["judgement_complete"] = not result.disabled
    return canonlint._json_safe(data)
