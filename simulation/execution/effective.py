"""运行期有效状态查询：基础证据 + **运行期事件**覆盖层。

* 基础状态（PR 01）永不被改写；这里只是读视图，并记录读取痕迹（`reads`）。
* **只认 `origin="executor"` 的覆盖层**：PR 02 的 `test-support` 测试覆盖不算正式事件的事实。
* 有效状态标明来源：`"base"`（流水推出）、`"base-assertion"`（**作者断言**，未经事件验证）、
  `"event"`（运行期事件提交）。
* **不掩盖基础冲突与未决**：`base_undecided` 始终报告基础属性的状态；无覆盖且基础结论未确定
  时，`value` 为 `None`（不取第一个候选）。
"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Attribute, Evidence, Status


@dataclass(frozen=True)
class EffectiveValue:
    axis: str
    subject: str
    value: str | None
    source: str  # "base" | "base-assertion" | "event"
    event_id: str | None
    evidence: tuple[Evidence, ...]
    base_status: Status
    base_resolution: str
    base_blocked_by: tuple[str, ...]
    base_undecided: bool


class EffectiveWorld:
    """运行实例的有效状态只读视图（每次构造读取当时的覆盖层快照）。"""

    def __init__(self, runtime):
        self._runtime = runtime
        self._reads: list[tuple[str, str]] = []
        self._exec_overrides = {
            (delta.axis, delta.subject): delta
            for delta in runtime.overrides() if delta.origin == "executor"
        }

    def state(self):
        return self._runtime.state()

    def clock(self):
        return self._runtime.clock()

    @property
    def reads(self) -> tuple[tuple[str, str], ...]:
        out: list[tuple[str, str]] = []
        for item in self._reads:
            if item not in out:
                out.append(item)
        return tuple(out)

    def record_read(self, axis: str, subject: str) -> None:
        self._reads.append((axis, subject))

    def effective(self, axis: str, subject: str) -> EffectiveValue:
        self.record_read(axis, subject)
        base = self._runtime.attribute(axis, subject)
        if base.resolution == "determined":
            base_value, base_source = base.value, "base"
        elif base.resolution == "assertion-only":
            base_value, base_source = base.value, "base-assertion"
        else:
            base_value, base_source = None, "base"
        evidence = tuple(
            ev for c in base.candidates if c.value == base_value for ev in c.support)
        base_undecided = base.resolution not in ("determined", "assertion-only")

        override = self._exec_overrides.get((axis, subject))
        if override is not None:
            return EffectiveValue(
                axis=axis, subject=subject, value=override.value, source="event",
                event_id=override.ref, evidence=evidence, base_status=base.status,
                base_resolution=base.resolution, base_blocked_by=base.blocked_by,
                base_undecided=base_undecided)
        return EffectiveValue(
            axis=axis, subject=subject, value=base_value, source=base_source,
            event_id=None, evidence=evidence, base_status=base.status,
            base_resolution=base.resolution, base_blocked_by=base.blocked_by,
            base_undecided=base_undecided)

    def existence_of(self, entity_id: str):
        """实体存在性的四值映射：已终结 → False；冲突 → Both；端点问题/无卡 → Unknown。

        返回 `(Status, 证据元组, 说明)`。
        """
        self.record_read("existence", entity_id)
        state = self._runtime.state()
        ex = state.existence(entity_id) if entity_id in state.entities else None
        if ex is not None:
            if ex.ended.status is Status.TRUE:
                return Status.FALSE, tuple(ex.end), "存在窗口已关闭（已死亡或被毁）"
            if ex.ended.status is Status.BOTH or ex.interval_conflict:
                return Status.BOTH, tuple(ex.end or ex.start), "存在窗口自相矛盾"
            if ex.blocked or ex.unordered:
                return Status.UNKNOWN, tuple(ex.blocked or ex.unordered), "存在端点未定序或残缺"
        entity = state.entities.get(entity_id)
        if entity is not None and entity.source == "card":
            support = tuple(ex.start) if ex is not None else ()
            return Status.TRUE, support, "有实体卡且无终结记录"
        if ex is not None and ex.start:
            return Status.TRUE, tuple(ex.start), "有开窗事件记录"
        return Status.UNKNOWN, (), "无实体卡且无开窗事件，未确认存在"
