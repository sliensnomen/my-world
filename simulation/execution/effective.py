"""运行期有效状态查询：基础证据 + **运行期事件**覆盖层。

* 基础状态（PR 01）永不被改写；这里只是读视图，并记录读取痕迹（`reads`）。
* **只认 `origin="executor"` 的覆盖层**（写入还受 `Runtime` 的受控凭据约束）：PR 02 的
  `test-support` 测试覆盖不算正式事件的事实。
* **来源与证据分开保存**：`direct_refs`（当前有效值的直接来源：正式事件或卡片）、`evidence`
  （支持当前值的直接证据，运行期事件来源时不拿基础历史证据冒充）、`base_evidence`（基础历史
  证据，含被替代的历史结论）、`event_id`（导致当前值的正式事件）。
* **不掩盖基础冲突与未决**：`base_undecided` 始终报告基础属性状态；无覆盖且基础未确定时
  `value` 为 `None`。
"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Evidence, Status


@dataclass(frozen=True)
class EffectiveValue:
    axis: str
    subject: str
    value: str | None
    source: str  # "base" | "base-assertion" | "event" | "missing-subject"
    event_id: str | None
    evidence: tuple[Evidence, ...]
    base_status: Status
    base_resolution: str
    base_blocked_by: tuple[str, ...]
    base_undecided: bool
    direct_refs: tuple[str, ...] = ()
    base_evidence: tuple[Evidence, ...] = ()


class EffectiveWorld:
    """运行实例的有效状态只读视图（O(1) 查单个覆盖项，不整表收集）。"""

    def __init__(self, runtime):
        self._runtime = runtime
        self._reads: list[tuple[str, str]] = []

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
        try:
            base = self._runtime.attribute(axis, subject)
        except KeyError:
            return EffectiveValue(
                axis=axis, subject=subject, value=None, source="missing-subject",
                event_id=None, evidence=(), base_status=Status.UNKNOWN,
                base_resolution="missing-subject", base_blocked_by=(), base_undecided=True,
                direct_refs=(), base_evidence=())

        base_value, base_source = None, "base"
        if base.resolution == "determined":
            base_value, base_source = base.value, "base"
        elif base.resolution == "assertion-only":
            base_value, base_source = base.value, "base-assertion"
        base_evidence = tuple(ev for c in base.candidates for ev in c.support)
        base_undecided = base.resolution not in ("determined", "assertion-only")

        delta = self._runtime.override(axis, subject)
        override = None
        if delta is not None and delta.origin == "executor":
            # 交叉核对运行实例的权威账本：没有对应正式事件记录支撑的 executor 覆盖不采信
            # （例如手写 PR 02 快照塞入的假覆盖），回退基础状态且不标 source="event"。
            record = (self._runtime.execution_lookup(delta.ref)
                      if delta.ref else None)
            if record is not None and any(
                    d.axis == delta.axis and d.subject == delta.subject and d.value == delta.value
                    for d in record.deltas):
                override = delta
        if override is not None:
            # 当前值的直接支持来自正式事件本身（direct_refs / event_id）；
            # 基础历史证据只放进 base_evidence，不冒充当前值的支持证据。
            return EffectiveValue(
                axis=axis, subject=subject, value=override.value, source="event",
                event_id=override.ref, evidence=(), base_status=base.status,
                base_resolution=base.resolution, base_blocked_by=base.blocked_by,
                base_undecided=base_undecided,
                direct_refs=(f"event:{override.ref}",), base_evidence=base_evidence)
        base_support = tuple(ev for c in base.candidates if c.value == base_value
                             for ev in c.support) if base_value is not None else ()
        direct_refs = tuple(dict.fromkeys(
            f"card:{e.card_id}" for e in base_support if e.card_id)) if base_value is not None else ()
        return EffectiveValue(
            axis=axis, subject=subject, value=base_value, source=base_source,
            event_id=None, evidence=base_support, base_status=base.status,
            base_resolution=base.resolution, base_blocked_by=base.blocked_by,
            base_undecided=base_undecided, direct_refs=direct_refs, base_evidence=base_evidence)

    def existence_of(self, entity_id: str):
        """实体存在性四值映射：冲突优先 Both → 明确终结 False → 端点/证据问题 Unknown → True。"""
        self.record_read("existence", entity_id)
        state = self._runtime.state()
        ex = state.existence(entity_id) if entity_id in state.entities else None
        if ex is not None:
            if (ex.ended.status is Status.BOTH or ex.created.status is Status.BOTH
                    or ex.interval_conflict):
                return Status.BOTH, tuple(ex.end or ex.start), "存在窗口自相矛盾"
            if ex.ended.status is Status.TRUE:
                return Status.FALSE, tuple(ex.end), "存在窗口已关闭（已死亡或被毁）"
            if ex.blocked or ex.unordered:
                return Status.UNKNOWN, tuple(ex.blocked or ex.unordered), "存在端点未定序或残缺"
        entity = state.entities.get(entity_id)
        if entity is not None and entity.source == "card":
            support = tuple(ex.start) if ex is not None else ()
            return Status.TRUE, support, "有实体卡且无终结记录"
        if ex is not None and ex.start:
            return Status.TRUE, tuple(ex.start), "有开窗事件记录"
        return Status.UNKNOWN, (), "无实体卡且无开窗事件，未确认存在"
