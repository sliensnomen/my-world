"""运行实例：共享不可变基础状态 + 独立覆盖层与时钟。

实例之间共享 PR 01 的基础状态（引用，不复制）；每个实例有自己的覆盖层、变更历史与世界
时钟。**任何实例的修改都不得影响其他实例、历史快照或作者原始资料**——运行时不写基础状态，
只经 `commit` / `advance_clock` 改自己的覆盖层与时钟。

基础状态的不可变性由三件事保证：

1. 基础状态**从缓存的载荷文本重建**，所以缓存文本与实时查询永远一致，外部传入的原始对象
   也污染不到运行实例；
2. 三张字典换成只读视图（`MappingProxyType`），值是冻结数据类、元组不可变——改共享状态
   会被直接拒绝；
3. 需要可改副本时用 `state_copy()`（私有深副本）。

V1 的状态变化是运行期覆盖层（见 `deltas`）：它不进入 PR 01 的证据体系，所以属性查询
（`attribute` / `state`）仍是 PR 01 语义，运行期声明单独由 `override` / `overrides` 给出。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType

from simulation.evidence import Attribute, Ordering
from simulation.world import WorldState

from .clock import ANCHOR_UNANCHORED, WorldClock
from .deltas import (ALLOWED_ORIGINS, EXECUTOR_WRITE_TOKEN, DeltaError,
                  StateDelta)
from .horizon import known_horizon as _known_horizon
from .identity import (RuntimeId, SnapshotId, as_runtime_id, as_snapshot_id,
                       content_fingerprint, new_runtime_id, new_snapshot_id)
from .serde import state_from_text, state_to_text
from .snapshot import Snapshot, SnapshotOrigin, validate_snapshot_semantics


def _frozen_state(state: WorldState) -> WorldState:
    """把三张字典换成只读视图；值是冻结数据类，元组不可变。"""
    return WorldState(
        root=state.root,
        entities=MappingProxyType(dict(state.entities)),
        timeline=state.timeline,
        attributes=MappingProxyType(dict(state.attributes)),
        existences=MappingProxyType(dict(state.existences)),
        anomalies=state.anomalies,
        unreadable=state.unreadable,
        issues=state.issues,
    )


def _mutable_copy(state: WorldState) -> WorldState:
    """私有可改副本：调用方自持，改不到共享基础状态。"""
    return WorldState(
        root=state.root,
        entities={key: copy.deepcopy(value) for key, value in state.entities.items()},
        timeline=tuple(copy.deepcopy(entry) for entry in state.timeline),
        attributes={key: copy.deepcopy(value) for key, value in state.attributes.items()},
        existences={key: copy.deepcopy(value) for key, value in state.existences.items()},
        anomalies=tuple(copy.deepcopy(item) for item in state.anomalies),
        unreadable=tuple(copy.deepcopy(item) for item in state.unreadable),
        issues=tuple(state.issues),
    )


@dataclass(frozen=True)
class InitialState:
    """初始世界状态：共享只读引用 + 缓存的载荷文本 + 世界来源指纹 + 已知时间上界。

    `known_horizon` 是**必填**字段：`None` 表示「已算出、上界未知」，与「还没算」是两种
    状态——创建实例不会因为它是 `None` 就重扫时间线。
    """

    state: WorldState
    base_state_text: str
    source_fingerprint: str
    known_horizon: float | int | None

    @classmethod
    def from_state(cls, state: WorldState) -> "InitialState":
        text = state_to_text(state)
        frozen = _frozen_state(state_from_text(text))
        return cls(frozen, text, content_fingerprint(text), _known_horizon(frozen))

    @classmethod
    def from_snapshot(cls, snapshot: Snapshot) -> "InitialState":
        # 恢复入口与文件加载共用同一套语义校验：来源绑定、变更来源、覆盖层重放、时间上界
        # 全部成立才接受——直接构造的 Snapshot 对象也绕不过这一条。
        state = validate_snapshot_semantics(snapshot, rebuild_state=True)
        frozen = _frozen_state(state)
        return cls(frozen, snapshot.base_state_text(), snapshot.source_fingerprint,
                   _known_horizon(frozen))


@dataclass(frozen=True)
class RuntimeOrigin:
    """运行实例的来源：直接从初始状态来，还是从某个快照恢复。"""

    kind: str  # "initial" | "snapshot"
    parent_snapshot_id: SnapshotId | None = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Runtime:
    """一次独立运行中的模拟世界。"""

    def __init__(self, *, runtime_id: RuntimeId, base: InitialState, clock: WorldClock,
                 overrides: dict, changes, origin: RuntimeOrigin, state_version: int = 0):
        self._runtime_id = runtime_id
        self._base = base
        self._clock = clock
        self._overrides = dict(overrides)
        self._changes = list(changes)
        self._origin = origin
        self._state_version = state_version
        self._execution_ledger: list = []
        self._execution_index: dict = {}

    # ---- 身份与来源 ------------------------------------------------------

    @property
    def runtime_id(self) -> RuntimeId:
        return self._runtime_id

    @property
    def source_fingerprint(self) -> str:
        return self._base.source_fingerprint

    @property
    def origin(self) -> RuntimeOrigin:
        return self._origin

    @property
    def base_state_text(self) -> str:
        """缓存的基础状态载荷文本——与 `state()` 永远一致。"""
        return self._base.base_state_text

    # ---- 逻辑状态 --------------------------------------------------------

    def state(self) -> WorldState:
        """基础状态（PR 01 语义），**共享只读视图**：改它会被拒绝。

        需要可改副本用 `state_copy()`。
        """
        return self._base.state

    def state_copy(self) -> WorldState:
        """基础状态的私有可改副本（O(状态规模)）。"""
        return _mutable_copy(self._base.state)

    def attribute(self, axis: str, subject: str) -> Attribute:
        """属性查询走 PR 01 语义；未知 id 抛 `KeyError`。"""
        state = self._base.state
        if subject not in state.entities:
            raise KeyError(f"世界里没有这个 id：{subject!r}"
                           "（既没有卡片，也没有被任何事件或断言引用）")
        found = state.attributes.get((axis, subject))
        return found if found is not None else Attribute(axis, subject)

    def clock(self) -> WorldClock:
        return self._clock

    # ---- 运行期覆盖层 ----------------------------------------------------

    def override(self, axis: str, subject: str) -> StateDelta | None:
        return self._overrides.get((axis, subject))

    def overrides(self) -> tuple[StateDelta, ...]:
        """当前覆盖层，按 (axis, subject) 稳定序。"""
        return tuple(self._overrides[key] for key in sorted(self._overrides))

    def changes(self) -> tuple[StateDelta, ...]:
        """变更历史，提交顺序。"""
        return tuple(self._changes)

    @property
    def state_version(self) -> int:
        """覆盖层被提交事务修改的次数（每次 `commit` / `commit_all` 递增 1）。"""
        return self._state_version

    def commit(self, delta) -> None:
        """非正式来源的单条提交。正式 `executor` 来源一律拒绝（须走执行器受控入口）。"""
        self.commit_all((delta,))

    def commit_all(self, deltas) -> None:
        """非正式来源的原子提交。

        普通调用者即使自己填 `origin="executor"` 也不能写正式状态（必须持有执行写入凭据）。
        测试用 `test-support` 覆盖不得覆盖、撤销或隐藏已生效的正式事件结果。
        """
        items = tuple(deltas)
        for delta in items:
            if isinstance(delta, StateDelta) and delta.origin == "executor":
                raise DeltaError("正式事件（origin='executor'）只能通过受控执行入口写入")
        for delta in items:
            if isinstance(delta, StateDelta) and delta.origin == "test-support":
                existing = self._overrides.get((delta.axis, delta.subject))
                if existing is not None and existing.origin == "executor":
                    raise DeltaError("test-support 覆盖不得覆盖、撤销或隐藏已生效的正式事件结果")
        self._apply_deltas(items)

    def _apply_deltas(self, items) -> None:
        for delta in items:
            if not isinstance(delta, StateDelta):
                raise DeltaError(f"提交必须是 StateDelta，得到 {type(delta).__name__}")
            delta.validate()
        for delta in items:
            key = (delta.axis, delta.subject)
            if delta.value is None:
                self._overrides.pop(key, None)
            else:
                self._overrides[key] = delta
            self._changes.append(delta)
        self._state_version += 1

    def commit_execution(self, deltas, record, *, token) -> None:
        """受控执行提交入口：正式状态与执行账本**共同成功或共同失败**。

        只有持有执行写入凭据的调用者（事件执行引擎）能调用；任一失败全部回滚。
        """
        if token is not EXECUTOR_WRITE_TOKEN:
            raise PermissionError("正式事件写入必须持有执行写入凭据")
        items = tuple(deltas)
        if any(d.origin != "executor" for d in items):
            raise DeltaError("正式执行提交只接受 origin='executor' 的差分")
        if any(d.ref != record.event_id.value for d in items):
            raise DeltaError("正式差分的事件引用必须指向提交它的事件记录")
        key_id = record.event_id.value
        if key_id in self._execution_index:
            raise DeltaError(f"事件 `{key_id}` 已在执行账本中")
        backup = self._execution_transaction_backup()
        try:
            self._apply_deltas(items)
            self._execution_ledger.append(record)
            self._execution_index[key_id] = record
        except Exception:
            self._restore_execution_transaction(backup)
            raise

    def _execution_transaction_backup(self):
        return (dict(self._overrides), list(self._changes), self._state_version,
                list(self._execution_ledger), dict(self._execution_index))

    def _restore_execution_transaction(self, backup) -> None:
        (self._overrides, self._changes, self._state_version,
         self._execution_ledger, self._execution_index) = backup

    def replay_executor_deltas(self, deltas, *, token) -> None:
        """历史差分重放专用（需执行写入凭据）：只写覆盖层差分，不生成新的账本条目。"""
        if token is not EXECUTOR_WRITE_TOKEN:
            raise PermissionError("正式事件差分重放需要执行写入凭据")
        items = tuple(deltas)
        for delta in items:
            if not isinstance(delta, StateDelta) or delta.origin != "executor":
                raise DeltaError("差分重放只接受 origin='executor' 的差分")
        self._apply_deltas(items)

    def execution_records(self) -> tuple:
        """当前运行历史的权威执行账本（按提交顺序）。"""
        return tuple(self._execution_ledger)

    def execution_lookup(self, event_id: str):
        """按事件 ID 索引查已提交记录（O(1)，不遍历历史）。"""
        return self._execution_index.get(event_id)

    def execution_count(self) -> int:
        return len(self._execution_ledger)

    def iter_execution_records(self, start: int = 0):
        return iter(self._execution_ledger[start:])

    def attach_execution_records(self, records, *, token=None) -> None:
        """恢复/重放用：凭执行写入凭据在空账本实例上首次挂接账本与索引，禁止事后覆盖。"""
        if token is not EXECUTOR_WRITE_TOKEN:
            raise PermissionError("挂接执行账本必须持有执行写入凭据")
        if self._execution_ledger:
            raise DeltaError("运行实例已有执行账本，禁止清空或覆盖重挂")
        records = list(records)
        ids = [r.event_id.value for r in records]
        if len(set(ids)) != len(ids):
            raise DeltaError("账本里出现重复事件 ID")
        for i, r in enumerate(records):
            if r.sequence != i:
                raise DeltaError(f"账本序号不连续：期望 {i}，得到 {r.sequence}")
        self._execution_ledger = list(records)
        self._execution_index = {r.event_id.value: r for r in records}

    def advance_clock(self, to) -> WorldClock:
        """推进世界时钟（单调不倒退；同刻允许相等）。"""
        self._clock = self._clock.advance(to)
        return self._clock

    # ---- 快照 ------------------------------------------------------------

    def snapshot(self, *, snapshot_id=None, created_at: str | None = None) -> Snapshot:
        identity = (new_snapshot_id() if snapshot_id is None else as_snapshot_id(snapshot_id))
        return Snapshot.build(
            snapshot_id=identity,
            created_at=created_at or _utc_now(),
            origin=SnapshotOrigin("runtime", self._runtime_id,
                                  self._origin.parent_snapshot_id),
            source_fingerprint=self._base.source_fingerprint,
            base_state_text=self._base.base_state_text,
            clock=self._clock,
            overrides=self.overrides(),
            changes=self.changes(),
        )


def create_runtime(source, *, runtime_id=None) -> Runtime:
    """从 PR 01 的世界状态（或已包装的 `InitialState`）创建运行实例。

    初始世界时间不替作者选：时钟初值 `None`（未锚定），`known_horizon` 记世界已知最新时刻。
    """
    base = source if isinstance(source, InitialState) else InitialState.from_state(source)
    clock = WorldClock(None, base.known_horizon, ANCHOR_UNANCHORED)
    return Runtime(
        runtime_id=new_runtime_id() if runtime_id is None else as_runtime_id(runtime_id),
        base=base, clock=clock, overrides={}, changes=(),
        origin=RuntimeOrigin("initial"))


def create_runtime_from_snapshot(snapshot: Snapshot, *, runtime_id=None,
                                state_version: int = 0) -> Runtime:
    """从快照创建运行实例：不读世界目录，来源关系记在 `RuntimeOrigin` 里。

    时钟的 `anchor` 保持快照里的原值（它记录「这个时间值当初是怎么锚定的」）；「从快照恢复」
    这件事由 `RuntimeOrigin` 记录，所以恢复后再拍快照，逻辑内容与原快照一致。
    """
    base = InitialState.from_snapshot(snapshot)
    return Runtime(
        runtime_id=new_runtime_id() if runtime_id is None else as_runtime_id(runtime_id),
        base=base,
        clock=snapshot.clock(),
        overrides={(delta.axis, delta.subject): delta for delta in snapshot.overrides()},
        changes=snapshot.changes(),
        origin=RuntimeOrigin("snapshot", snapshot.snapshot_id),
        state_version=state_version,
    )
