"""classlint 的共享条目与世界视图。

本模块只负责把共享 RawEntry 变成 classlint 判定视图：条目边、个人关系语境和
全库关系图。规则和 CLI 日程仍由 classlint 驱动与 judges Pack 拥有。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from store import model as shared_model
from store import parse as shared
from store import policy as shared_policy

PERSONAL_RELATIONS = ("kin", "allegiance", "bond", "affinity", "history")
PERSONAL_RELATION_ATTRS = ("what", "note")

Edge = shared.Relation


class ConfigError(ValueError):
    pass


def canonical_rel(name: str) -> str:
    return shared.canonical_relation_name(name)


def _personal_relation_edges(e: "Entry") -> tuple[list[Edge], list[str]]:
    edges: list[Edge] = []
    errors: list[str] = []
    for rel in PERSONAL_RELATIONS:
        raw = e.meta.get(rel)
        if raw is None:
            continue
        if not isinstance(raw, list):
            errors.append(f"`{rel}` 必须是列表")
            continue
        for item in raw:
            if isinstance(item, str):
                if item.strip():
                    edges.append(Edge(rel, item, {}))
                else:
                    errors.append(f"`{rel}` 的 id 不能是空串")
                continue
            if not isinstance(item, dict):
                errors.append(f"`{rel}` 的元素必须是 id 或对象")
                continue
            target = item.get("id")
            if not isinstance(target, str) or not target.strip():
                errors.append(f"`{rel}` 的对象式元素必须含字符串 `id`")
                continue
            extra = sorted(set(item) - {"id", *PERSONAL_RELATION_ATTRS})
            if extra:
                errors.append(f"`{rel}` 关系属性 `{extra[0]}` 未定义"
                              f"（允许 {'、'.join(PERSONAL_RELATION_ATTRS)}）")
            attrs: dict[str, str] = {}
            for key in PERSONAL_RELATION_ATTRS:
                if key not in item:
                    continue
                if not isinstance(item[key], str):
                    errors.append(f"`{rel}` 的 `{key}` 必须是字符串")
                else:
                    attrs[key] = item[key]
            edges.append(Edge(rel, target, attrs))
    return edges, errors


@dataclass
class Finding:
    rule: str
    level: str
    entry: str
    message: str

    def __str__(self) -> str:
        return f"[{self.rule}] {self.level:7s} {self.entry}: {self.message}"


@dataclass
class Entry(shared_model.Entry):
    depends_on_requires_annotations = shared_policy.CLASSLINT_POLICY.depends_on_requires_annotations
    rename_near_miss_edges = shared_policy.CLASSLINT_POLICY.rename_near_miss_edges

    @cached_property
    def edges(self) -> tuple[list[Edge], list[Finding]]:
        errs = [Finding("CL104", "error", self.rel, e.msg)
                for e in self.relation_shape_errors]
        edges = list(self.relations)
        personal, perrors = _personal_relation_edges(self)
        edges.extend(personal)
        errs.extend(Finding("CL104", "error", self.rel, msg) for msg in perrors)
        return edges, errs


class World:
    def __init__(self, entries: list[Entry], index: dict[str, Entry]):
        self.entries = entries
        self.index = index
        self.rel_of: dict[str, str] = {e.id: e.rel for e in entries if e.id is not None}
        self.edges: list[tuple[str, Edge, str]] = []
        for e in entries:
            if e.id is None:
                continue
            for edge in e.edges[0]:
                self.edges.append((e.id, edge, e.rel))
                if edge.rel == "derives_legitimacy_from" and edge.target in index:
                    self.edges.append(
                        (edge.target, Edge("legitimizes", e.id,
                                           {"note": edge.attrs.get("note", "")}), e.rel))

    def edges_of(self, rel: str) -> list[tuple[str, Edge, str]]:
        want = canonical_rel(rel)
        return [(s, e, rel_) for s, e, rel_ in self.edges if e.rel == want]

    def find_edge(self, src: str, rels: set[str], dst: str) -> Edge | None:
        for s, e, _rel in self.edges:
            if s == src and e.rel in rels and e.target == dst:
                return e
        return None
