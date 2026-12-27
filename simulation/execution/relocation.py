"""位置变化（Relocation）：在显式声明的通行关系下移动，只改 `location`。

通行关系来自规则构造参数 `edges`（显式声明的 `(起点, 终点)` 对），**禁止凭常识认定任意两处
互达**：不在表中的 `(起点, 终点)` 默认给 Unknown（无法证明可达）；`strict_edges=True` 时给
False（依据明确禁止规则拒绝）。
"""
from __future__ import annotations

from simulation import Status

from .conditions import ConditionResult
from .rules import (EffectSpec, EventRule, exists_condition, input_condition,
                    time_condition, value_condition, version_condition)


class RelocationRule(EventRule):
    rule_id = "relocation"
    version = 1
    event_type = "relocation"
    read_axes = ("location",)
    write_axes = ("location",)
    input_spec = "objects 恰 1 个移动实体；params.to=目标地点；params.from=声明起点（可选）"
    conflict_spec = "location 单值；同刻移动串行提交按账本顺序"

    def __init__(self, edges=(), *, mechanism: str = "declared-edges", strict_edges: bool = False):
        if not isinstance(mechanism, str) or not mechanism:
            raise ValueError("移动机制 mechanism 必须是非空字符串")
        pairs = set()
        for pair in tuple(edges):
            pair = tuple(pair)
            if len(pair) != 2 or not all(isinstance(x, str) and x for x in pair):
                raise ValueError(f"edges 的项必须是 (起点, 终点) 非空字符串对：{pair!r}")
            pairs.add(pair)
        self._edges = frozenset(pairs)
        self.mechanism = mechanism
        self.strict_edges = bool(strict_edges)
        self.conflict_spec = f"通行关系由机制 `{mechanism}` 显式声明；strict={self.strict_edges}"

    def check_inputs(self, proposal):
        objs_ok = len(proposal.objects) == 1
        to = proposal.param("to")
        to_ok = isinstance(to, str) and bool(to)
        from_ = proposal.param("from")
        from_ok = from_ is None or (isinstance(from_, str) and bool(from_))
        return (
            version_condition(proposal, self.version),
            input_condition("input_mover", objs_ok, f"objects={list(proposal.objects)}，需恰 1 个"),
            input_condition("input_to", to_ok, f"目标地点 params.to={to!r}"),
            input_condition("input_from", from_ok, f"声明起点 params.from={from_!r}"),
        )

    def _destination_condition(self, proposal, world) -> ConditionResult:
        to = proposal.param("to") or ""
        status, evidence, detail = world.existence_of(to)
        entity = world.state().entities.get(to)
        if status is Status.TRUE and entity is not None and entity.type is not None \
                and entity.type != "location":
            return ConditionResult("destination_exists", Status.FALSE,
                                   detail=f"目标 `{to}` 是 {entity.type}，不是 location")
        return ConditionResult("destination_exists", status,
                               support=evidence if status is not Status.FALSE else (),
                               negation=evidence if status is Status.FALSE else (),
                               detail=detail if status is Status.TRUE else detail)

    def preconditions(self, proposal, world):
        mover = proposal.objects[0] if proposal.objects else ""
        to = proposal.param("to") or ""
        declared_from = proposal.param("from")
        eff_loc = world.effective("location", mover)
        current_loc = eff_loc.value if (eff_loc.source == "event" or not eff_loc.base_undecided) else None

        if declared_from is not None:
            from_cond = value_condition("from_matches_current", eff_loc, declared_from, "当前位置")
        else:
            from_cond = ConditionResult("from_matches_current", Status.UNKNOWN,
                                        detail="未声明起点 params.from，也未假定")

        if eff_loc.source == "event" or not eff_loc.base_undecided:
            if current_loc is None:
                reach_status, reach_detail = Status.UNKNOWN, "当前位置未知，无法判断可达性"
            elif (current_loc, to) in self._edges:
                reach_status, reach_detail = Status.TRUE, f"机制 {self.mechanism} 声明 {current_loc}→{to} 可达"
            elif self.strict_edges:
                reach_status, reach_detail = Status.FALSE, f"机制 {self.mechanism} 未声明 {current_loc}→{to} 可达（明确禁止）"
            else:
                reach_status, reach_detail = Status.UNKNOWN, f"无法证明 {current_loc}→{to} 可达（未声明不等于禁止）"
        elif eff_loc.base_status is Status.BOTH or eff_loc.base_resolution == "conflict":
            reach_status, reach_detail = Status.BOTH, "当前位置存在冲突，可达性未定"
        else:
            reach_status, reach_detail = Status.UNKNOWN, "当前位置未决，无法判断可达性"

        return (
            time_condition(proposal, world),
            exists_condition("mover_exists", world, mover),
            self._destination_condition(proposal, world),
            from_cond,
            ConditionResult("mechanism_and_reachability", reach_status, detail=reach_detail,
                            origin_refs=(f"rule:{self.rule_id}@{self.version}",)),
        )

    def effects(self, proposal, world):
        mover = proposal.objects[0]
        to = proposal.param("to")
        return (EffectSpec("location", mover, to),)
