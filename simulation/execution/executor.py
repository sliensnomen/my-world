"""事件执行引擎：验证与执行分离、四值前置、原子提交、执行账本与重放。

核心原则：**候选事件没有修改世界的权限**。只有通过验证并完成提交的事件才能改变正式运行
状态；单独验证（`validate`）对世界是纯只读的。
"""
from __future__ import annotations

from simulation.runtime.deltas import StateDelta
from simulation.runtime.runtime import InitialState, Runtime, create_runtime, create_runtime_from_snapshot
from simulation.runtime.serde import SnapshotError
from simulation import WorldState

from .effective import EffectiveWorld
from .errors import ProposalError, RuleError
from .proposal import EventProposal
from .records import (COMMITTED, CONFLICT, DUPLICATE, ERROR, REJECTED, UNRESOLVED,
                      ExecutionRecord, ExecutionResult)
from .rules import RuleRegistry
from .validation import ValidationResult

_VERDICT_STATUS = {
    "rejected": REJECTED, "unresolved": UNRESOLVED, "conflict": CONFLICT,
}


class ExecutionEngine:
    """一次运行所用的执行器；持有正式执行账本（只记 Committed）与非正式尝试记录。"""

    def __init__(self, rules=(), *, registry: RuleRegistry | None = None):
        self.registry = registry if registry is not None else RuleRegistry()
        for rule in rules:
            self.registry.register(rule)
        self._ledger: list[ExecutionRecord] = []
        self._attempts: list[ExecutionResult] = []

    @property
    def ledger(self) -> tuple[ExecutionRecord, ...]:
        return tuple(self._ledger)

    def load_records(self, records) -> None:
        """把恢复出来的已提交记录装入账本：序列号必须连续、事件 ID 不得重复。"""
        items = list(records)
        for i, record in enumerate(items):
            if not isinstance(record, ExecutionRecord):
                raise SnapshotError("账本项必须是 ExecutionRecord")
            if record.sequence != i:
                raise SnapshotError(f"账本序号不连续：期望 {i}，得到 {record.sequence}")
        ids = [r.event_id.value for r in items]
        if len(set(ids)) != len(ids):
            raise SnapshotError("账本里出现重复的事件 ID")
        self._ledger = items

    @property
    def attempts(self) -> tuple[ExecutionResult, ...]:
        """非 Committed 的处理结果（仅进程内参考，**不写入快照正式历史**）。"""
        return tuple(self._attempts)

    # ---- 验证（纯只读） --------------------------------------------------

    def validate(self, proposal: EventProposal, runtime: Runtime) -> ValidationResult:
        """单独验证：不改世界、不改时钟、不写账本、不动快照；可反复调用。"""
        if not isinstance(proposal, EventProposal):
            raise ProposalError(f"提案必须是 EventProposal，得到 {type(proposal).__name__}")
        digest = proposal.digest()
        try:
            rule = self.registry.get(proposal.event_type, proposal.rule_version)
        except RuleError as e:
            return ValidationResult.build(
                conditions=(self._fail_condition("registered_type", str(e)),),
                proposal_id=proposal.event_id, proposal_digest=digest, rule_id=proposal.event_type,
                rule_version=proposal.rule_version, state_version=runtime.state_version,
                clock_now=runtime.clock().now, reasons=(str(e),))
        world = EffectiveWorld(runtime)
        conditions = tuple(rule.check_inputs(proposal)) + tuple(rule.preconditions(proposal, world))
        return ValidationResult.build(
            conditions=conditions, proposal_id=proposal.event_id, proposal_digest=digest,
            rule_id=rule.rule_id, rule_version=rule.version, state_version=runtime.state_version,
            clock_now=world.clock().now, reads=world.reads)

    @staticmethod
    def _fail_condition(name: str, detail: str):
        from simulation import Status
        from .conditions import ConditionResult
        return ConditionResult(name, Status.FALSE, detail=detail)

    # ---- 执行（先重新验证，再原子提交） ----------------------------------

    def execute(self, proposal: EventProposal, runtime: Runtime, *,
                expected: ValidationResult | None = None) -> ExecutionResult:
        if not isinstance(proposal, EventProposal):
            raise ProposalError(f"提案必须是 EventProposal，得到 {type(proposal).__name__}")
        key = proposal.event_id.value
        digest = proposal.digest()

        # 过期或不匹配的验证结果不能直接当执行凭据
        if expected is not None and expected.proposal_digest != digest:
            return self._remember(ExecutionResult(
                status=REJECTED, event_id=proposal.event_id,
                reasons=("提供的验证结果与当前提案内容不符（提案 digest 不同）",)))

        # 防重复：只按「已提交」账本判定，不同历史分支各自独立
        for record in self._ledger:
            if record.event_id.value == key:
                if record.proposal_digest == digest:
                    return ExecutionResult(status=DUPLICATE, event_id=proposal.event_id,
                                           record=record, duplicate_of=record.event_id.value,
                                           reasons=("相同事件已执行过，不重复产生效果",))
                return self._remember(ExecutionResult(
                    status=REJECTED, event_id=proposal.event_id,
                    reasons=(f"事件 ID `{key}` 已用于内容不同的提案，明确拒绝",)))

        # 8.2 执行前重新检查条件（总是重新验证，不信任旧结果）
        extra_reasons: list[str] = []
        if expected is not None and expected.state_version != runtime.state_version:
            extra_reasons.append(
                f"状态版本已变化（{expected.state_version}→{runtime.state_version}），已重新验证")
        vr = self.validate(proposal, runtime)
        if vr.verdict != "valid":
            return self._remember(ExecutionResult(
                status=_VERDICT_STATUS[vr.verdict], event_id=proposal.event_id, validation=vr,
                reasons=tuple(extra_reasons) + tuple(vr.reasons)))

        try:
            rule = self.registry.get(proposal.event_type, proposal.rule_version)
            world = EffectiveWorld(runtime)
            effects = tuple(rule.effects(proposal, world))
        except Exception as e:  # noqa: BLE001 —— 规则内部异常：模拟器/规则错误，不改世界
            return self._remember(ExecutionResult(
                status=ERROR, event_id=proposal.event_id, validation=vr,
                reasons=(f"规则效果生成出错（未写入正式状态）：{type(e).__name__}: {e}",)))

        # 写入范围检查：规则只能改声明的轴（越界即拒绝，不留任何部分结果）
        bad_axes = sorted({spec.axis for spec in effects if spec.axis not in rule.write_axes})
        if bad_axes:
            return self._remember(ExecutionResult(
                status=REJECTED, event_id=proposal.event_id, validation=vr,
                reasons=(f"规则越界写入：声明写 {list(rule.write_axes)}，却试图修改 {bad_axes}",)))
        seen: set[tuple[str, str]] = set()
        for spec in effects:
            ident = (spec.axis, spec.subject)
            if ident in seen:
                return self._remember(ExecutionResult(
                    status=ERROR, event_id=proposal.event_id, validation=vr,
                    reasons=(f"一次事件对同一属性 {ident} 给出多个写入，无法原子确定",)))
            seen.add(ident)

        before_world = EffectiveWorld(runtime)
        before = tuple((spec.axis, spec.subject, before_world.effective(spec.axis, spec.subject).value)
                       for spec in effects)
        clock_now = runtime.clock().now
        deltas = tuple(
            StateDelta(subject=spec.subject, axis=spec.axis, value=spec.value,
                       origin="executor",
                       reason=f"{proposal.event_type}@{rule.version} ({key})",
                       at=clock_now, ref=key)
            for spec in effects)

        # 原子提交：PR 02 的 commit_all 先全量校验再一次写入；异常一律不进正式账本
        try:
            runtime.commit_all(deltas)
        except Exception as e:  # noqa: BLE001 —— 提交失败：世界未变，标 Error 而非行动失败
            return self._remember(ExecutionResult(
                status=ERROR, event_id=proposal.event_id, validation=vr,
                reasons=(f"状态差分原子提交失败（未留下部分正式结果）：{e}",)))

        after = tuple((spec.axis, spec.subject, spec.value) for spec in effects)
        record = ExecutionRecord(
            sequence=len(self._ledger), event_id=proposal.event_id, proposal=proposal,
            proposal_digest=digest, rule_id=rule.rule_id, rule_version=rule.version,
            runtime_id=str(runtime.runtime_id), world_time=clock_now, origin=proposal.origin,
            conditions=vr.conditions, reads=vr.reads, before=before, after=after,
            deltas=deltas, parents=tuple(str(p) for p in proposal.parents),
            reason="; ".join(extra_reasons) or "前置条件全部成立，原子提交")
        self._ledger.append(record)
        return ExecutionResult(status=COMMITTED, event_id=proposal.event_id, record=record,
                               validation=vr, reasons=record.reason.split("; ") if record.reason else ())

    def _remember(self, result: ExecutionResult) -> ExecutionResult:
        self._attempts.append(result)
        return result

    # ---- 重放与一致性核对 ------------------------------------------------

    @staticmethod
    def _runtime_from_base(base_source) -> Runtime:
        if isinstance(base_source, Runtime):
            # 用基础状态另起干净实例（不带原实例的覆盖层）
            return create_runtime(InitialState.from_state(base_source.state()))
        if isinstance(base_source, InitialState):
            return create_runtime(base_source)
        if isinstance(base_source, WorldState):
            return create_runtime(base_source)
        from simulation.runtime.snapshot import Snapshot
        if isinstance(base_source, Snapshot):
            return create_runtime_from_snapshot(base_source)
        raise SnapshotError(f"无法从 {type(base_source).__name__} 重建基础运行实例")

    def replay(self, base_source, records=None) -> Runtime:
        """按提交顺序重放已提交记录的效果差分，返回新运行实例（不重复验证）。"""
        runtime = self._runtime_from_base(base_source)
        for record in (self._ledger if records is None else records):
            runtime.commit_all(record.deltas)
        return runtime

    def verify_ledger(self, runtime: Runtime, records=None) -> None:
        """核对账本自洽、身份不重复、重放结果与 `runtime` 的正式覆盖层一致；不符抛 `SnapshotError`。"""
        items = list(self._ledger if records is None else records)
        seen_ids: set[str] = set()
        last_time = None
        for record in items:
            key = record.event_id.value
            if key in seen_ids:
                raise SnapshotError(f"账本里事件 `{key}` 重复出现")
            seen_ids.add(key)
            if last_time is not None and record.world_time is not None and record.world_time < last_time:
                raise SnapshotError("账本里事件世界时间出现倒退")
            if record.world_time is not None:
                last_time = record.world_time
            if record.proposal.digest() != record.proposal_digest:
                raise SnapshotError("账本里某条记录的提案与指纹不符")

        replayed = self.replay(runtime, records=items)
        expected = {(d.axis, d.subject): (d.value, d.ref)
                    for d in replayed.overrides() if d.origin == "executor"}
        actual = {(d.axis, d.subject): (d.value, d.ref)
                  for d in runtime.overrides() if d.origin == "executor"}
        if expected != actual:
            raise SnapshotError("账本重放结果与当前有效覆盖层不一致（历史与差分不一致）")
