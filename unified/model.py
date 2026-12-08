"""统一世界的原始事实、双判定视图与治理边界。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from judges.cl.model import Entry as ClassEntry
from judges.cl.model import World as ClassWorld
from store import model as shared_model
from store.layout import iter_entry_paths
from store.parse import RawEntry, read_frontmatter
from unified.config import MANIFEST_NAME, WorldConfig, load_world_config

GOVERNANCE_FIELDS = frozenset({
    "author", "date", "status", "load_bearing", "layer",
    "superseded_by", "ai_assisted",
})

Entry = shared_model.Entry


def is_governed(raw: RawEntry) -> bool:
    return any(key in raw.meta for key in GOVERNANCE_FIELDS)


@dataclass
class WorldSources:
    root: Path
    raw_entries: list[RawEntry]
    index: dict[str, RawEntry]
    issues: list[shared_model.ShapeIssue]
    config: WorldConfig | None


@dataclass
class WorldViews:
    sources: WorldSources
    ca_entries: list[Entry]
    ca_index: dict[str, Entry]
    class_entries: list[ClassEntry]
    class_index: dict[str, ClassEntry]
    class_world: ClassWorld

    @property
    def root(self) -> Path:
        return self.sources.root

    @property
    def config(self) -> WorldConfig | None:
        return self.sources.config


def scan_sources(root: Path) -> WorldSources:
    config = None
    if (root / MANIFEST_NAME).is_file():
        config = load_world_config(root)
    raw_entries = [read_frontmatter(path, root) for path in iter_entry_paths(root)]
    index: dict[str, RawEntry] = {}
    issues: list[shared_model.ShapeIssue] = []
    for entry in raw_entries:
        if entry.parse_error or not entry.id:
            continue
        if entry.id in index:
            issues.append(shared_model.ShapeIssue(
                "CA114", entry.rel,
                f"id `{entry.id}` 重复：{index[entry.id].rel} 与 {entry.rel}"
                "（后者不入索引，别人引用这个 id 时指的是前者；它自己的引用照旧检查）"))
        else:
            index[entry.id] = entry
    return WorldSources(root=root, raw_entries=raw_entries, index=index,
                        issues=issues, config=config)


def build_views(sources: WorldSources) -> WorldViews:
    ca_entries: list[Entry] = [
        raw.as_entry(Entry if is_governed(raw) else ClassEntry)
        for raw in sources.raw_entries
    ]
    class_entries = [raw.as_entry(ClassEntry) for raw in sources.raw_entries]

    ca_index: dict[str, Entry] = {}
    for entry in ca_entries:
        if entry.parse_error or not entry.id:
            continue
        ca_index.setdefault(entry.id, entry)

    class_index: dict[str, ClassEntry] = {}
    for entry in class_entries:
        if entry.parse_error or not entry.id:
            continue
        class_index.setdefault(entry.id, entry)

    return WorldViews(
        sources=sources,
        ca_entries=ca_entries,
        ca_index=ca_index,
        class_entries=class_entries,
        class_index=class_index,
        class_world=ClassWorld(class_entries, class_index),
    )
