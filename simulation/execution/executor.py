"""事件执行引擎：验证与执行分离、四值前置、原子提交、执行账本与历史一致性验证。

核心原则：**候选事件没有修改世界的权限**。只有通过验证并完成提交的事件才能改变正式运行
状态；单独验证（`validate`）对世界是纯只读。引擎**绑定一个运行历史实例**，权威账本存在该
运行实例上——更换引擎不会遗忘已提交事件，跨实例执行会被拒绝。
"""
from __future__ import annotations

from simulation import Status
from simulation.runtime.deltas import EXECUTOR_WRITE_TOKEN, StateDelta
from simulation.runtime.runtime import InitialState, Runtime, create_runtime, create_runtime_from_snapshot
from simulation.runtime.serde import SnapshotError
from simulation import WorldState

from .conditions import ConditionResult
from .effective import EffectiveWorld
from .errors import ExecutionError, ProposalError, RuleError, RuleExecutionFault
from .proposal import EventProposal
from .records import (COMMITTED, CONFLICT, DUPLICATE, ERROR, REJECTED, UNRESOLVED,
                      ExecutionRecord, ExecutionResult)
from .rules import EffectSpec, RuleRegistry, time_condition
from .validation import ValidationResult

_VERDICT_STATUS = {
    "rejected": REJECTED, "unresolved": UNRESOLVED, "conflict": CONFLICT,
}


def _parents_condition(proposal: EventProposal, runtime: Runtime) -> ConditionResult:
    """执行器统一保证的基础因果引用合法性。"""
    parents = [str(p) for p in proposal.parents]
    if str(proposal.event_id) in parents:
        return ConditionResult("causal_parents", Status.FALSE, detail="提案不能把自身声明为因果父事件")
    entities = runtime.state().entities
    bad = []
    for pid in parents:
        in_history = runtime.execution_lookup(pid) is not None
        in_base = pid in entities and entities[pid].is_event_card
        if not (in_history or in_base):
            bad.append(pid)
    if bad:
        return ConditionResult("causal_parents", Status.FALSE,
                               detail=f"因果父事件无法在当前历史或合法基础来源中解析：{bad}")
    return ConditionResult("causal_parents", Status.TRUE,
                           detail=f"父事件引用均可解析（{len(parents)} 个）" if parents else "无前置父事件")


class ExecutionEngine:
    """绑定一个运行历史实例的执行器；规则注册表可共享，权威账本归运行实例所有。"""

    def __init__(self, runtime: Runtime, rules=(), *, registry: RuleRegistry | None = None):
        if not isinstance(runtime, Runtime):
            raise ExecutionError(f"执行器必须绑定 Runtime，得到 {type(runtime).__name__}")
        self._runtime = runtime
        self.registry = registry if registry is not None else RuleRegistry()
        for rule in rules:
            self.registry.register(rule)
        self._attempts: list[ExecutionResult] = []

    @property
    def runtime(self) -> Runtime:
        return self._runtime

    @property
    def ledger(self) -> tuple[ExecutionRecord, ...]:
        """绑定运行实例的权威执行账本（只含 Committed）。"""
        return self._runtime.execution_records()

    @property
    def attempts(self) -> tuple[ExecutionResult, ...]:
        """非 Committed 的处理结果（仅进程内参考，**不写入持久化正式历史**）。"""
        return tuple(self._attempts)

    def _check_bound(self, runtime: Runtime | None) -> Runtime:
        if runtime is not None and runtime is not self._runtime:
            raise ExecutionError("执行器已绑定某条运行历史，拒绝用它操作另一运行实例")
        return self._runtime

    # ---- 验证（纯只读） --------------------------------------------------

    def validate(self, proposal: EventProposal, runtime: Runtime | None = None, *, world=None) -> ValidationResult:
        if not isinstance(proposal, EventProposal):
            raise ProposalError(f"提案必须是 EventProposal，得到 {type(proposal).__name__}")
        rt = self._check_bound(runtime)
        digest = proposal.digest()
        try:
            rule = self.registry.get(proposal.event_type, proposal.rule_version)
        except RuleError as e:
            return ValidationResult.build(
                conditions=(self._fail_condition("registered_type", str(e)),),
                proposal_id=proposal.event_id, proposal_digest=digest, rule_id=proposal.event_type,
                rule_version=proposal.rule_version, state_version=rt.state_version,
                clock_now=rt.clock().now, reasons=(str(e),))
        world = EffectiveWorld(rt) if world is None else world
        try:
            specific = tuple(rule.check_inputs(proposal)) + tuple(rule.preconditions(proposal, world))
        except Exception as e:  # noqa: BLE001 —— 规则实现异常不抛成推演崩溃
            raise RuleExecutionFault(f"规则 `{rule.rule_id}` 验证实现异常：{type(e).__name__}: {e}") from e
        # 执行器统一兜底：世界时间合法性与基础因果引用（不依赖具体规则主动调用）
        conditions = (time_condition(proposal, world),
                      _parents_condition(proposal, rt)) + specific
        return ValidationResult.build(
            conditions=conditions, proposal_id=proposal.event_id, proposal_digest=digest,
            rule_id=rule.rule_id, rule_version=rule.version, state_version=rt.state_version,
            clock_now=world.clock().now, reads=world.reads)

    @staticmethod
    def _fail_condition(name: str, detail: str) -> ConditionResult:
        return ConditionResult(name, Status.FALSE, detail=detail)

    # ---- 执行 ------------------------------------------------------------

    def execute(self, proposal: EventProposal, runtime: Runtime | None = None, *,
                expected: ValidationResult | None = None) -> ExecutionResult:
        rt = self._check_bound(runtime)
        if not isinstance(proposal, EventProposal):
            raise ProposalError(f"提案必须是 EventProposal，得到 {type(proposal).__name__}")
        key = proposal.event_id.value
        digest = proposal.digest()

        if expected is not None and expected.proposal_digest != digest:
            return self._remember(ExecutionResult(
                status=REJECTED, event_id=proposal.event_id,
                reasons=("提供的验证结果与当前提案内容不符（提案 digest 不同）",)))

        # O(1) 索引查重：不遍历历史
        existing = rt.execution_lookup(key)
        if existing is not None:
            if existing.proposal_digest == digest:
                return self._remember(ExecutionResult(
                    status=DUPLICATE, event_id=proposal.event_id, record=existing,
                    duplicate_of=existing.event_id.value,
                    reasons=("相同事件已执行过，不重复产生效果",)))
            return self._remember(ExecutionResult(
                status=REJECTED, event_id=proposal.event_id,
                reasons=(f"事件 ID `{key}` 已用于内容不同的提案，明确拒绝",)))

        extra_reasons: list[str] = []
        if expected is not None and expected.state_version != rt.state_version:
            extra_reasons.append(
                f"状态版本已变化（{expected.state_version}→{rt.state_version}），已重新验证")
        try:
            vr = self.validate(proposal)
        except RuleExecutionFault as e:
            return self._remember(ExecutionResult(
                status=ERROR, event_id=proposal.event_id,
                reasons=(f"{e}（未写入正式状态）",)))
        if vr.verdict != "valid":
            return self._remember(ExecutionResult(
                status=_VERDICT_STATUS[vr.verdict], event_id=proposal.event_id, validation=vr,
                reasons=tuple(extra_reasons) + tuple(vr.reasons)))

        try:
            rule = self.registry.get(proposal.event_type, proposal.rule_version)
            effects = tuple(rule.effects(proposal, EffectiveWorld(rt)))
        except Exception as e:  # noqa: BLE001
            return self._remember(ExecutionResult(
                status=ERROR, event_id=proposal.event_id, validation=vr,
                reasons=(f"规则效果生成出错（未写入正式状态）：{type(e).__name__}: {e}",)))

        try:
            if any(not isinstance(spec, EffectSpec) for spec in effects):
                raise TypeError("规则效果必须是 EffectSpec 实例")
            bad_axes = sorted({spec.axis for spec in effects if spec.axis not in rule.write_axes})
            if bad_axes:
                return self._remember(ExecutionResult(
                    status=REJECTED, event_id=proposal.event_id, validation=vr,
                    reasons=(f"规则越界写入：声明写 {list(rule.write_axes)}，却试图修改 {bad_axes}",)))
            if not effects:
                return self._remember(ExecutionResult(
                    status=REJECTED, event_id=proposal.event_id, validation=vr,
                    reasons=("事件未产生任何效果（空效果不得提交为正式事件）",)))

            entities = rt.state().entities
            ghost_subjects = sorted({spec.subject for spec in effects if spec.subject not in entities})
            if ghost_subjects:
                return self._remember(ExecutionResult(
                    status=REJECTED, event_id=proposal.event_id, validation=vr,
                    reasons=(f"效果写入目标不在实体索引中，禁止隐式创建缺失实体：{ghost_subjects}",)))

            seen: set[tuple[str, str]] = set()
            for spec in effects:
                ident = (spec.axis, spec.subject)
                if ident in seen:
                    return self._remember(ExecutionResult(
                        status=ERROR, event_id=proposal.event_id, validation=vr,
                        reasons=(f"一次事件对同一属性 {ident} 给出多个写入，无法原子确定",)))
                seen.add(ident)

            before_world = EffectiveWorld(rt)
            before = tuple((spec.axis, spec.subject, before_world.effective(spec.axis, spec.subject).value)
                           for spec in effects)
            if all(old == spec.value for (_, _, old), spec in zip(before, effects)):
                return self._remember(ExecutionResult(
                    status=REJECTED, event_id=proposal.event_id, validation=vr,
                    reasons=("事件效果与当前有效状态无差异（无实际状态差异不得提交）",)))

            clock_now = rt.clock().now
            deltas = tuple(
                StateDelta(subject=spec.subject, axis=spec.axis, value=spec.value,
                           origin="executor",
                           reason=f"{proposal.event_type}@{rule.version} ({key})",
                           at=clock_now, ref=key)
                for spec in effects)
            after = tuple((spec.axis, spec.subject, spec.value) for spec in effects)
            record = ExecutionRecord(
                sequence=rt.execution_count(), event_id=proposal.event_id, proposal=proposal,
                proposal_digest=digest, rule_id=rule.rule_id, rule_version=rule.version,
                runtime_id=str(rt.runtime_id), world_time=clock_now, origin=proposal.origin,
                conditions=vr.conditions, reads=vr.reads, before=before, after=after,
                deltas=deltas, parents=tuple(str(p) for p in proposal.parents),
                reason="; ".join(extra_reasons) or "前置条件全部成立，原子提交")
        except Exception as e:  # noqa: BLE001 —— 畸形效果/处理异常一律归 Error，不裸抛调用方
            return self._remember(ExecutionResult(
                status=ERROR, event_id=proposal.event_id, validation=vr,
                reasons=(f"规则效果校验与转换出错（未写入正式状态）：{type(e).__name__}: {e}",)))

        # 正式状态与账本同事务：一起成功或一起回滚
        try:
            rt.commit_execution(deltas, record, token=EXECUTOR_WRITE_TOKEN)
        except Exception as e:  # noqa: BLE001
            return self._remember(ExecutionResult(
                status=ERROR, event_id=proposal.event_id, validation=vr,
                reasons=(f"正式状态与账本原子提交失败（已回滚，未留部分结果）：{e}",)))
        return ExecutionResult(status=COMMITTED, event_id=proposal.event_id, record=record,
                               validation=vr, reasons=tuple(record.reason.split("; ")))

    def _remember(self, result: ExecutionResult) -> ExecutionResult:
        self._attempts.append(result)
        return result

    # ---- 差分重放与历史一致性验证（分开两件事） --------------------------

    @staticmethod
    def _runtime_from_base(base_source) -> Runtime:
        if isinstance(base_source, Runtime):
            return create_runtime(InitialState.from_state(base_source.state()))
        if isinstance(base_source, InitialState):
            return create_runtime(base_source)
        if isinstance(base_source, WorldState):
            return create_runtime(base_source)
        from simulation.runtime.snapshot import Snapshot
        if isinstance(base_source, Snapshot):
            return create_runtime_from_snapshot(base_source)
        raise SnapshotError(f"无法从 {type(base_source).__name__} 重建基础运行实例")

    def replay(self, base_source=None, records=None, *, target_clock=None) -> Runtime:
        """**差分重放**：按账本顺序把已提交差分写进新实例、同步世界时钟并把被重放记录原样挂上新实例账本（不重新执行规则）。"""
        source = self._runtime if base_source is None else base_source
        runtime = self._runtime_from_base(source)
        items = list(self.ledger if records is None else records)
        for record in items:
            if record.world_time is not None:
                try:
                    runtime.advance_clock(record.world_time)
                except ValueError as e:
                    raise SnapshotError(f"重放时世界时间倒退：{e}") from e
            runtime.replay_executor_deltas(record.deltas, token=EXECUTOR_WRITE_TOKEN)
        if target_clock is not None:
            runtime.advance_clock(target_clock)
        try:
            # 把被重放的历史记录原样挂到新实例账本（不新建条目），使 EffectiveWorld 能交叉核对
            runtime.attach_execution_records(items, token=EXECUTOR_WRITE_TOKEN)
        except ValueError as e:
            raise SnapshotError(f"差分重放历史记录结构不完整：{e}") from e
        return runtime

    def verify_history(self, runtime: Runtime, records=None, *, registry=None) -> None:
        """**历史一致性验证**：逐事件核对序号、身份、前后状态、差分、变更历史、时间与引用。

        这比最终覆盖层比对严格：即使两条历史最终状态相同，中间前置状态矛盾也会被检出。
        （重放执行规则本身属于后续阶段。）
        """
        items = list(self.ledger if records is None else records)
        ids: set[str] = set()
        for i, rec in enumerate(items):
            if rec.sequence != i:
                raise SnapshotError(f"执行序号不连续：位置 {i} 的记录序号为 {rec.sequence}")
            if rec.event_id != rec.proposal.event_id:
                raise SnapshotError(f"序号 {i} 的记录事件 ID 与提案身份不一致")
            if rec.event_id.value in ids:
                raise SnapshotError(f"事件 `{rec.event_id.value}` 在账本里重复")
            ids.add(rec.event_id.value)
            if rec.proposal.digest() != rec.proposal_digest:
                raise SnapshotError(f"记录 `{rec.event_id.value}` 的提案与指纹不符")
            if rec.rule_version != rec.proposal.rule_version:
                raise SnapshotError(f"记录 `{rec.event_id.value}` 的规则版本与提案不符")
            if not isinstance(rec.rule_id, str) or not rec.rule_id:
                raise SnapshotError(f"记录 `{rec.event_id.value}` 的 rule_id 必须是非空字符串")
            if rec.origin != rec.proposal.origin:
                raise SnapshotError(f"记录 `{rec.event_id.value}` 的 origin 与提案不一致")
            if tuple(rec.parents) != tuple(str(p) for p in rec.proposal.parents):
                raise SnapshotError(f"记录 `{rec.event_id.value}` 的 parents 与提案不一致")
            if not rec.conditions:
                raise SnapshotError(f"记录 `{rec.event_id.value}` 的验证条件记录为空")
            if any(c.required and c.status is not Status.TRUE for c in rec.conditions):
                raise SnapshotError(f"记录 `{rec.event_id.value}` 存在未成立的必要前提条件")
            if registry is not None:
                rule = registry.get(rec.proposal.event_type, rec.rule_version)
                if rule.rule_id != rec.rule_id:
                    raise SnapshotError(f"记录 `{rec.event_id.value}` 的 rule_id 与注册规则不符")

        current: dict[tuple[str, str], str | None] = {}

        def eff_val(axis: str, subject: str):
            if (axis, subject) in current:
                return current[(axis, subject)]
            attr = runtime.state().attributes.get((axis, subject))
            if attr is not None and attr.resolution in ("determined", "assertion-only"):
                return attr.value
            return None

        last_time = None
        applied: list[StateDelta] = []
        for rec in items:
            key = rec.event_id.value
            # 时间相容：已提交正式记录必须有确定世界时间，提案时间、事件时间、差分时间一致
            if rec.world_time is None:
                raise SnapshotError(f"事件 `{key}` 的正式记录缺少已确定的世界时间 world_time")
            if rec.proposal.at != rec.world_time:
                raise SnapshotError(f"事件 `{key}` 的时间与提案请求时间不相容")
            if last_time is not None and rec.world_time < last_time:
                raise SnapshotError("账本世界时间出现倒退")
            last_time = rec.world_time

            if not rec.deltas or not rec.after:
                raise SnapshotError(f"事件 `{key}` 的正式差分或执行后状态为空（空效果不得入账）")
            dkeys = tuple((d.axis, d.subject) for d in rec.deltas)
            akeys = tuple((axis, subject) for axis, subject, _ in rec.after)
            bkeys = tuple((axis, subject) for axis, subject, _ in rec.before)
            if len(set(dkeys)) != len(dkeys):
                raise SnapshotError(f"事件 `{key}` 的差分包含重复的属性键")
            if bkeys != dkeys or akeys != dkeys:
                raise SnapshotError(
                    f"事件 `{key}` 的 before/after 键集合与差分键集合不一致或顺序不对应")

            for axis, subject, old_value in rec.before:
                actual_before = eff_val(axis, subject)
                if actual_before != old_value:
                    raise SnapshotError(
                        f"事件 `{key}` 的执行前状态与此前历史产生的有效状态矛盾："
                        f"{axis}/{subject} 此前为 {actual_before!r}，记录声称 {old_value!r}")
            for (axis, subject, value), delta in zip(rec.after, rec.deltas):
                if delta.axis != axis or delta.subject != subject or delta.value != value:
                    raise SnapshotError(f"事件 `{key}` 的执行后状态与对应差分不一致")
            for delta in rec.deltas:
                if delta.origin != "executor" or delta.ref != rec.event_id.value:
                    raise SnapshotError(f"事件 `{key}` 的差分来源或事件引用错误")
                if delta.at != rec.world_time:
                    raise SnapshotError(f"事件 `{key}` 的差分时间与事件时间不相容")

            # 推进模拟状态
            for delta in rec.deltas:
                current[(delta.axis, delta.subject)] = delta.value
            applied.extend(rec.deltas)

        # 正式差分与 PR 02 变更历史逐项对应
        changes_exec = [d for d in runtime.changes() if d.origin == "executor"]
        if applied != changes_exec:
            raise SnapshotError("账本正式差分与 PR 02 变更历史（origin='executor'）不能逐项对应")

        # 最终覆盖层与完整重放一致
        expected = {(d.axis, d.subject): (d.value, d.ref)
                    for d in self.replay(runtime, items, target_clock=runtime.clock().now).overrides()
                    if d.origin == "executor"}
        actual = {(d.axis, d.subject): (d.value, d.ref)
                  for d in runtime.overrides() if d.origin == "executor"}
        if expected != actual:
            raise SnapshotError("最终覆盖层与完整差分重放结果不一致")

    def verify_ledger(self, runtime: Runtime, records=None) -> None:
        self.verify_history(runtime, records=records)
