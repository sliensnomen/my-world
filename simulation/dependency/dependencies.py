"""读写、观察、约束与间接依赖声明；区分潜在读取和单次实际读取。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.execution.rules import EventRule
from simulation.cognition.visibility import VisibilityRule

from .errors import RuleDependencyError
from .identity import AttributeAddress


@dataclass(frozen=True)
class DependencyEdge:
    source: AttributeAddress
    target: AttributeAddress
    kind: str
    rule_id: str
    version: int


@dataclass(frozen=True)
class DependencyClosure:
    addresses: tuple[AttributeAddress, ...]
    cyclic: bool


class DependencyGraph:
    def __init__(self):
        self._edges: list[DependencyEdge] = []
        self._adjacency: dict[AttributeAddress, list[DependencyEdge]] = {}
        self.version = 0

    def add_edge(self, source: AttributeAddress, target: AttributeAddress, *,
                 kind="read", rule_id="constraint", version=1):
        if not isinstance(source, AttributeAddress) or not isinstance(target, AttributeAddress):
            raise RuleDependencyError("依赖边端点必须是 AttributeAddress")
        if not isinstance(kind, str) or not kind or not isinstance(rule_id, str) or not rule_id:
            raise RuleDependencyError("依赖边的 kind 和 rule_id 必须非空")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise RuleDependencyError("依赖边版本必须是正整数")
        edge = DependencyEdge(source, target, kind, rule_id, version)
        self._edges.append(edge)
        self._adjacency.setdefault(source, []).append(edge)
        self._adjacency.setdefault(target, [])
        self.version += 1
        return edge

    @property
    def edges(self):
        return tuple(self._edges)

    def indirect_dependencies(self, start, *, max_depth=None) -> DependencyClosure:
        if start not in self._adjacency:
            return DependencyClosure((), False)
        result = []
        seen = {start}
        queue = [(start, 0)]
        cyclic = False
        while queue:
            node, depth = queue.pop(0)
            if max_depth is not None and depth >= max_depth:
                continue
            for edge in self._adjacency.get(node, ()):
                if edge.target == start:
                    cyclic = True
                    continue
                if edge.target not in seen:
                    seen.add(edge.target)
                    result.append(edge.target)
                    queue.append((edge.target, depth + 1))
        return DependencyClosure(tuple(result), cyclic)

    def _simple_cycles(self):
        cycles = []
        nodes = list(self._adjacency)
        for start in nodes:
            stack = [(start, [start])]
            while stack:
                node, path = stack.pop()
                for edge in self._adjacency.get(node, ()):
                    if edge.target == start:
                        cycles.append(tuple(path))
                    elif edge.target not in path:
                        stack.append((edge.target, path + [edge.target]))
        unique = {}
        for cycle in cycles:
            rotations = [cycle[i:] + cycle[:i] for i in range(len(cycle))]
            canonical = min(rotations, key=lambda c: tuple(a.key() for a in c))
            unique[tuple(a.key() for a in canonical)] = canonical
        return list(unique.values())

    def cycles(self) -> tuple:
        result = []
        for cycle in self._simple_cycles():
            edges = []
            for index, source in enumerate(cycle):
                target = cycle[(index + 1) % len(cycle)]
                matches = [e for e in self._adjacency.get(source, ()) if e.target == target]
                if matches:
                    edges.append(matches[0])
            stages = {node.stage for node in cycle}
            cross_time = len(stages) > 1 and edges and all(edge.kind == "feedback" for edge in edges)
            if not cross_time:
                result.append(cycle)
        return tuple(result)

    def has_cycle(self) -> bool:
        return bool(self.cycles())


@dataclass(frozen=True)
class RuleDependency:
    rule_id: str
    version: int
    event_type: str
    read_axes: tuple[str, ...]
    write_axes: tuple[str, ...]
    complete: bool = False
    extra_read_axes: tuple[str, ...] = ()
    extra_addresses: tuple[AttributeAddress, ...] = ()

    @classmethod
    def from_event_rule(cls, rule, *, complete=False, extra_read_axes=(), extra_addresses=()):
        if not isinstance(rule, EventRule):
            raise RuleDependencyError("rule 必须是 PR03 EventRule")
        axes = tuple(dict.fromkeys((*rule.read_axes, *extra_read_axes)))
        return cls(rule.rule_id, rule.version, rule.event_type, axes, tuple(rule.write_axes),
                   bool(complete), tuple(extra_read_axes), tuple(extra_addresses))

    def to_dict(self):
        return {"rule_id": self.rule_id, "version": self.version, "event_type": self.event_type,
                "read_axes": list(self.read_axes), "write_axes": list(self.write_axes),
                "complete": self.complete, "extra_read_axes": list(self.extra_read_axes),
                "extra_addresses": [a.to_dict() for a in self.extra_addresses]}


@dataclass(frozen=True)
class ObservationDependency:
    rule_id: str
    version: int
    event_type: str
    visibility_rule: VisibilityRule

    @classmethod
    def from_visibility_rule(cls, rule: VisibilityRule):
        if not isinstance(rule, VisibilityRule):
            raise RuleDependencyError("观察依赖必须来自 PR04 VisibilityRule")
        return cls(rule.rule_id, rule.version, rule.event_type, rule)

    def location_subjects(self, proposal) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.visibility_rule.candidate_receivers(proposal)))

    def to_dict(self):
        return {"rule_id": self.rule_id, "version": self.version, "event_type": self.event_type,
                "rule": {"receiver_mode": self.visibility_rule.receiver_mode,
                         "visible_fields": list(self.visibility_rule.visible_fields)}}
